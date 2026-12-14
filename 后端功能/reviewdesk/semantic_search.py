"""Revision-bound concept retrieval with optional local vector reranking."""

import math

from . import ollama_client
from .api import ApiError
from .context import redact_secrets
from .retrieval import QUERY_ALIASES, tokenize

_CONCEPTS = (
    '身份验证 登录 登陆 鉴权 认证 login signin auth authenticate credential password',
    '权限 授权 角色 permission authorize access role',
    '价格 定价 折扣 优惠 打折 价钱 price pricing discount coupon',
    '支付 付款 结账 收款 pay payment checkout charge',
    '合计 求和 总额 总价 total sum subtotal',
    '分数 成绩 评级 等级 评分 score grade rating',
    '过滤 筛选 过滤器 filter match matches visible',
    '风险 严重性 严重程度 risk severity',
    '排序 排名 sort sorted rank order',
    '持久化 保存 写入 落盘 存储 save store write persist dump',
    '读取 导入 加载 读入 load read fetch import',
    '验证 校验 检查 validate verify check',
    '异常 报错 错误 失败 error exception failed raise',
    '查找 搜索 查询 检索 find query lookup search retrieve',
    '移除 删除 清空 delete remove clear',
    '转换 格式化 解析 parse convert format',
    '缓存 缓冲 cache memoize',
    '网络 请求 接口 request http endpoint route',
)


def _expand(query: str) -> str:
    words = set(tokenize(query))
    expanded = []
    for group in _CONCEPTS:
        terms = group.split()
        if any(t in words or (not t.isascii() and t in query) for t in terms):
            expanded.extend(terms)
    for label, aliases in QUERY_ALIASES.items():
        if words.intersection(aliases):
            expanded.append(label)
    return ' '.join(t for t in dict.fromkeys(expanded) if t not in words)[:1000]


def _lexical(store, revision_id, query):
    scores, reasons = {}, {}
    for text, weight, reason in ((query, 1, '关键词与静态索引'), (_expand(query), .75, '中英文概念扩展')):
        if not text:
            continue
        seen = set()
        for row in store.search(revision_id, text, limit=50, strategy='hybrid'):
            key = row['symbol_id']
            if key not in seen:
                seen.add(key)
                scores[key] = scores.get(key, 0) + weight * 10 / (9 + row['rank'])
                reasons.setdefault(key, []).append(reason)
    return scores, reasons


def _candidates(store, revision_id, scores, with_vectors):
    """Keep lexical leaders and leave unused slots for symbols with no lexical overlap."""
    top = sorted(scores, key=lambda k: (-scores[k], k))[:48]
    with store._connection() as db:
        result = {}
        columns = 'id,path,qualified_name,start_line,purpose'
        if top:
            params = ','.join('?' for _ in top)
            rows = db.execute(f'SELECT {columns} FROM symbols WHERE revision_id=? AND id IN ({params})',
                              (revision_id, *top))
            result.update((row['id'], row) for row in rows)
        truncated = False
        if with_vectors:
            rows = db.execute(f'''SELECT {columns} FROM symbols WHERE revision_id=?
                ORDER BY kind='module',path,start_line,id LIMIT 49''', (revision_id,))
            for row in rows:
                if len(result) == 48 and row['id'] not in result:
                    truncated = True
                    break
                result[row['id']] = row
    return result, truncated


def start_search(workspace, *, revision_id: str, query: str, model: str = '') -> str:
    """Submit a local search. Only explicit model selection permits loopback requests."""
    if not isinstance(query, str) or not query.strip() or len(query) > 500 or '\x00' in query:
        raise ValueError('请填写 1 至 500 字的检索问题。')
    if model != '':
        ollama_client.validate_model(model)
    workspace.knowledge.require_revision(revision_id)

    def search(job):
        workspace.store.update_job(job, 'running', 10, '检索当前版本的词法、符号与调用索引')
        scores, reasons = _lexical(workspace.knowledge, revision_id, query.strip())
        candidates, truncated = _candidates(workspace.knowledge, revision_id, scores, bool(model))
        mode, warnings = 'local', []
        if model and candidates:
            keys = [workspace.key(provider) for provider in ('deepseek', 'openai')]

            def sanitized(text):
                for key in keys:
                    if key:
                        text = text.replace(key, '<REDACTED>')
                return redact_secrets(text)[:1200]

            texts = [sanitized(query)]
            texts.extend(sanitized(f"{row['path']} {row['qualified_name']} {row['purpose']}")
                         for row in candidates.values())
            workspace.store.update_job(job, 'running', 55, '使用本机模型比较符号摘要')
            try:
                question, *vectors = ollama_client.embed(model, texts)
            except ApiError as exc:
                warnings.append(f'{exc} 本次仅返回本地词法和静态索引结果。')
            else:
                mode = 'embedding'
                if truncated:
                    warnings.append('仅对当前版本的 48 个候选符号计算向量相似度。')
                for key, vector in zip(candidates, vectors, strict=True):
                    cosine = max(-1., min(1., math.sumprod(question, vector)))
                    scores[key] = .4 * scores.get(key, 0) / 1.75 + .6 * max(0., cosine)
                    reasons.setdefault(key, []).append(f'向量余弦 {cosine:.3f}')
        results = []
        for key in sorted(candidates, key=lambda k: (-scores.get(k, 0), k)):
            if scores.get(key, 0) <= 0:
                continue
            row = candidates[key]
            results.append({'path': row['path'], 'line': row['start_line'], 'name': row['qualified_name'],
                            'reason': '，'.join(reasons[key]), 'score': round(scores[key], 6)})
            if len(results) == 20:
                break
        return {'revision_id': revision_id, 'mode': mode, 'results': results, 'warnings': warnings}

    return workspace.submit('semantic_search', search)
