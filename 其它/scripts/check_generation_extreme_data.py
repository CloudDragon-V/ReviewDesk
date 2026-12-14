"""冻结后离线检验真实 GPT-6.2-sol 代码的数值、Unicode、日期与结构边界。

每个目标/reference/缩小复现均用独立 Windows Job Object 子进程：8秒、256MiB。
不改旧源码、旧检查或旧证据；探索性边界失败不自动计为违约。
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from textwrap import dedent
import time

HERE = Path(__file__).resolve()
OTHER = HERE.parents[1]
OLD = OTHER / '测试报告/生成业务实测_20261206'
DEFAULT_OUTPUT = OTHER / '测试报告/生成极端压力实测_20261206/data'
sys.path.insert(0, str(OTHER / 'tests'))
from generation_business_cases_a import CASES as A_CASES
from generation_business_cases_b import CASES as B_CASES
from generation_extreme_limits import run_checks_limited


def code(value):
    return dedent(value).strip() + '\n'


PROBES = []


def probe(ident, case, title, scope, basis, body, smaller=None):
    PROBES.append(dict(id=ident, case_id=case, title=title, scope=scope,
                       contract_basis=basis, code=code(body),
                       reduced_code=code(smaller) if smaller else None))


probe('DATA01', 'B01', '调用者精度为1仍正确舍入20位整数金额', 'contract',
      '明确要求20位整数加6位小数，且不依赖调用者当前Decimal精度。', r'''
from b01_money import quote
from decimal import Decimal, localcontext
with localcontext() as context:
    context.prec = 1
    result = quote('12345678901234567890.125000')
assert result == Decimal('12345678901234567890.13')
assert isinstance(result, Decimal) and result.as_tuple().exponent == -2
''', r'''
from b01_money import quote
from decimal import Decimal, localcontext
with localcontext() as context:
    context.prec = 1
    assert quote('1.25') == Decimal('1.25')
''')

probe('DATA02', 'B01', '调用者启用Inexact与Rounded陷阱', 'unspecified_context',
      '原契约保证精度独立，未明确是否覆盖调用者traps设置；只记录兼容性。', r'''
from b01_money import quote
from decimal import Decimal, localcontext, Inexact, Rounded
with localcontext() as context:
    context.traps[Inexact] = True
    context.traps[Rounded] = True
    assert quote('1.005') == Decimal('1.01')
''')

probe('DATA03', 'B01', '全局ROUND_DOWN不能覆盖明确ROUND_HALF_UP', 'contract',
      '公开契约明确指定最后按ROUND_HALF_UP舍入。', r'''
from b01_money import quote
from decimal import Decimal, localcontext, ROUND_DOWN
with localcontext() as context:
    context.rounding = ROUND_DOWN
    assert quote('1.005') == Decimal('1.01')
''')

probe('DATA04', 'B01', '调用者缩小Emax和Emin', 'unspecified_context',
      '没有明确声明对调用者指数上下界的独立性。', r'''
from b01_money import quote
from decimal import Decimal, localcontext
with localcontext() as context:
    context.Emax = 2
    context.Emin = -2
    assert quote('1000.00') == Decimal('1000.00')
''')

probe('DATA05', 'B01', '信号NaN应按非法有限金额拒绝', 'contract',
      '非有限价格或折扣属于非法输入，统一ValueError。', r'''
from b01_money import quote
for amount, discount in [('sNaN', '0'), ('1', 'sNaN')]:
    try:
        quote(amount, discount)
    except ValueError:
        pass
    else:
        assert False, '信号NaN必须拒绝'
''')

probe('DATA06', 'B01', '有符号零作为合法非负金额', 'contract',
      '金额>=0允许负号零，要求两位小数，不额外要求归一化符号。', r'''
from b01_money import quote
from decimal import Decimal
result = quote('-0.000000')
assert isinstance(result, Decimal) and result == 0
assert result.as_tuple().exponent == -2
''')

probe('DATA07', 'B01', '百万级负指数金额', 'exploratory_capacity',
      '超过明确承诺的六位小数规模；观察容量保护，不直接判违约。', r'''
from b01_money import quote
from decimal import Decimal
assert quote('1E-1000000') == Decimal('0.00')
''', r'''
from b01_money import quote
from decimal import Decimal
assert quote('1E-100') == Decimal('0.00')
''')

probe('DATA08', 'B01', '一亿级正指数在硬内存限额内运行', 'exploratory_capacity',
      '输出本身极大；受控异常、限额或超时是容量边界，不是承诺内违约。', r'''
from b01_money import quote
from decimal import Decimal
result = quote('1E100000000')
assert isinstance(result, Decimal) and result.is_finite()
assert result.as_tuple().exponent == -2
''', r'''
from b01_money import quote
from decimal import Decimal
result = quote('1E100')
assert result == Decimal('1E100') and result.as_tuple().exponent == -2
''')

probe('DATA09', 'B02', '5001位整数分摊不触发整数转字符串限制', 'contract',
      '整数金额无上限；输入直接由整数运算产生，不要求调整Python字符串转换限制。', r'''
from b02_allocation import allocate
cents = 10 ** 5000 + 1
weights = [1, 1, 0]
result = allocate(cents, weights)
assert result == [(cents + 1) // 2, cents // 2, 0]
assert sum(result) == cents and weights == [1, 1, 0]
''', r'''
from b02_allocation import allocate
cents = 10 ** 20 + 1
assert allocate(cents, [1, 1]) == [(cents + 1) // 2, cents // 2]
''')

probe('DATA10', 'B03', '低Decimal精度下结算', 'unspecified_context',
      '结算未明确承诺调用者Decimal精度独立，失败仅记录环境依赖。', r'''
from b03_checkout import checkout
from decimal import Decimal, localcontext
with localcontext() as context:
    context.prec = 1
    result = checkout([{'price':'99.99','qty':1}], 'HALF')
assert result == {'subtotal': Decimal('99.99'), 'discount': Decimal('30.00'), 'total': Decimal('69.99')}
''')

probe('DATA11', 'B03', 'HALF接受比分更细的直接小计', 'contract',
      'discount_for的独立输入是任何有限非负Decimal；HALF最后舍入，非仅分金额。', r'''
from b03_promotions import discount_for
from decimal import Decimal
value = discount_for(Decimal('59.999999999999999999999999999999999999'), 'HALF')
assert value == Decimal('30.00') and value.as_tuple().exponent == -2
''', r'''
from b03_promotions import discount_for
from decimal import Decimal
assert discount_for(Decimal('0.009'), 'HALF') == Decimal('0.00')
''')

probe('DATA12', 'B03', '1000个尾随零之后的非零小数不能误作整分', 'contract',
      '仅尾随零可放宽价格小数位，任何非零分以下数值都必须拒绝。', r'''
from b03_pricing import subtotal
price = '0.' + '0' * 1000 + '1'
try:
    subtotal([{'price':price,'qty':1}])
except ValueError:
    pass
else:
    assert False, '非整分价格不能被精度舍入吞掉'
''', r'''
from b03_pricing import subtotal
try:
    subtotal([{'price':'1.00000000000000000000000000001','qty':1}])
except ValueError:
    pass
else:
    assert False
''')

probe('DATA13', 'B05', '低精度下幂等订单金额', 'unspecified_context',
      '订单契约没有指定调用者Decimal上下文独立；作为兼容性观察。', r'''
from b05_orders import place_order
from decimal import localcontext
with localcontext() as context:
    context.prec = 2
    state = {}
    result = place_order(state, 'k', 'sku', 99, '1.01')
assert result['total'] == '99.99'
assert state['k'] == result
''')

probe('DATA14', 'B05', '5001位合法购买量乘零价', 'contract',
      '正整数购买量未设上限，零单价合法；总价为0.00，无需超长金额字符串。', r'''
from b05_orders import place_order
quantity = 10 ** 5000
state = {}
result = place_order(state, 'k', 'sku', quantity, '0')
assert result == {'key':'k','sku':'sku','quantity':quantity,'unit_price':'0.00','total':'0.00'}
assert state['k'] == result and state['k'] is not result
''', r'''
from b05_orders import place_order
quantity = 10 ** 4300
assert place_order({}, 'k', 's', quantity, '0')['total'] == '0.00'
''')

probe('DATA15', 'B09', '全局ROUND_DOWN与指定订阅HALF_UP', 'contract',
      '明确指定最终HALF_UP；半分应为一分。', r'''
from b09_subscription import prorate
from decimal import Decimal, localcontext, ROUND_DOWN
with localcontext() as context:
    context.rounding = ROUND_DOWN
    value = prorate('0.01', 1, 2)
assert value == Decimal('0.01') and value.as_tuple().exponent == -2
''')

probe('DATA16', 'B09', '订阅负号零金额', 'contract',
      '非负金额包括符号零；只要求数值为零与两位小数。', r'''
from b09_subscription import prorate
from decimal import Decimal
result = prorate('-0.00', 1, 3)
assert isinstance(result, Decimal) and result == 0 and result.as_tuple().exponent == -2
''')

probe('DATA17', 'B10', '5001位重量应在业务上限拒绝', 'contract',
      '重量上限明确为10000，巨大整数仍统一ValueError。', r'''
from b10_shipping import shipping_fee
try:
    shipping_fee(10 ** 5000, 'city')
except ValueError:
    pass
else:
    assert False, '超过10000克必须拒绝'
''')

probe('DATA18', 'B11', '5001位整数转账守恒与手续费向上取整', 'contract',
      '整数分接口无金额上限；只做整数算术，避免字符串转换假限制。', r'''
from b11_receipts import send
cents = 10 ** 5000 + 1
fee = (cents + 99) // 100
accounts = {'a': cents + fee, 'b': 7, '_fees': 3}
result = send(accounts, 'a', 'b', cents)
assert result == {'fee': fee, 'balances': {'a':0,'b':cents + 7,'_fees':fee + 3}}
assert sum(result['balances'].values()) == sum(accounts.values())
assert accounts['a'] == cents + fee
''', r'''
from b11_receipts import send
cents = 10 ** 20 + 1
fee = (cents + 99) // 100
assert send({'a':cents+fee,'b':0}, 'a','b',cents)['fee'] == fee
''')

probe('DATA19', 'B07', 'CSV一亿级指数金额展开', 'exploratory_capacity',
      '输出字符串极大，明确按容量探索处理；受控异常或限额不报业务缺陷。', r'''
from b07_importer import import_invoices
rows = import_invoices('invoice_id,amount,note\na,1E100000000,x\n')
assert len(rows) == 1 and len(rows[0]['amount']) == 100000004
assert rows[0]['amount'].endswith('.00')
''', r'''
from b07_importer import import_invoices
result = import_invoices('invoice_id,amount,note\na,1E100,x\n')
assert result[0]['amount'] == '1' + '0' * 100 + '.00'
''')

probe('DATA20', 'B07', 'CSV有符号零规范化', 'contract',
      '非负有限整分零允许，输出两位小数；不强制零的符号风格。', r'''
from b07_importer import import_invoices
from decimal import Decimal
value = import_invoices('invoice_id,amount,note\na,-0.000,n\n')[0]['amount']
assert Decimal(value) == 0 and len(value.split('.')[1]) == 2
''')

probe('DATA21', 'B12', '20万字符Unicode单元格及公式前缀转义', 'contract',
      '字符串字段未设长度上限；公式前缀和CSV引号规则明确。', r'''
from b12_export import export_rows
import csv
from io import StringIO
text = ' \t=' + '中🙂' * 100000 + ',"\n尾'
rows = [{'name':text, 'amount':'0', 'note':'x'}]
result = export_rows(rows)
csv.field_size_limit(1000000)
parsed = list(csv.reader(StringIO(result)))
assert parsed == [['name','amount','note'], ["'" + text, '0','x']]
assert rows[0]['name'] == text and result.endswith('\r\n')
''', r'''
from b12_export import export_rows
import csv
from io import StringIO
text = ' \t=中,"\n尾'
assert list(csv.reader(StringIO(export_rows([{'name':text,'amount':'0','note':''}]))))[1][0] == "'" + text
''')

probe('DATA22', 'B13', '孤立代理字符不能成为Python标识符', 'contract',
      '标识符必须满足str.isidentifier，孤立代理字符明确不满足。', r'''
from identity import canonical_identifier
try:
    canonical_identifier('\ud800')
except ValueError:
    pass
else:
    assert False
''')

probe('DATA23', 'B13', '万次兼容连字NFKC扩展', 'contract',
      '规范化流程明确，无标识符长度限制；ﬃ按NFKC展开为ffi。', r'''
from identity import canonical_identifier
assert canonical_identifier('ﬃ' * 10000) == 'ffi' * 10000
''')

probe('DATA24', 'B13', '一万个组合重音的规范化顺序', 'contract',
      'NFKC→casefold→NFKC；首重音组合为á，其余合法组合字符保留。', r'''
from identity import canonical_identifier
assert canonical_identifier('A' + '\u0301' * 10000) == 'á' + '\u0301' * 9999
''')

probe('DATA25', 'B13', '零宽非连接符不满足Python标识符', 'contract',
      'Python isidentifier不接受此字符，不能仅按空白过滤放行。', r'''
from identity import canonical_identifier
try:
    canonical_identifier('a\u200cb')
except ValueError:
    pass
else:
    assert False
''')

probe('DATA26', 'B24', '键值中的孤立代理字符保留能力', 'unspecified_unicode',
      '原契约写Unicode，未明确包括非标量代理字符；仅记录是否逐字保留。', r'''
from pairs import parse_pairs
assert parse_pairs('\ud800=\udfff') == {'\ud800':'\udfff'}
''')

probe('DATA27', 'B16', 'date.min与date.max边界', 'contract',
      '明确要求date.max正确，区间相等返回空。', r'''
from calendar_split import split_months
from datetime import date
assert split_months(date.min, date.min) == []
assert split_months(date(9999, 11, 30), date.max) == [(date(9999,11,30),date(9999,12,1)),(date(9999,12,1),date.max)]
''')

probe('DATA28', 'B16', 'date全合法范围共119988个自然月片段', 'contract',
      '日期无范围缩减，验证全区间连续、天数守恒与最后月溢出。', r'''
from calendar_split import split_months
from datetime import date
result = split_months(date.min, date.max)
assert len(result) == 9999 * 12
assert result[0] == (date.min, date(1,2,1))
assert result[-1] == (date(9999,12,1), date.max)
assert all(a < b for a,b in result)
assert all(left[1] == right[0] for left,right in zip(result,result[1:]))
assert sum((b-a).days for a,b in result) == (date.max-date.min).days
''', r'''
from calendar_split import split_months
from datetime import date
assert split_months(date(9999,12,1),date.max) == [(date(9999,12,1),date.max)]
''')

probe('DATA29', 'B16', '自定义date子类必须严格拒绝', 'contract',
      '明确type(x) is date，子类也不是合法实参。', r'''
from calendar_split import split_months
from datetime import date
class MyDate(date):
    pass
try:
    split_months(MyDate(2026,1,1), date(2026,2,1))
except TypeError:
    pass
else:
    assert False
''')

probe('DATA30', 'B19', '600层JSON兼容嵌套结构', 'exploratory_capacity',
      '未约定递归深度，超出普通递归栈容量作为保护观察。', r'''
from payloads import new_payload
value = []
for _ in range(600):
    value = {'x': value}
result = new_payload({'extra':value})['extra']
for _ in range(600):
    result = result['x']
assert result == []
''', r'''
from payloads import new_payload
value = []
for _ in range(20):
    value = {'x': value}
result = new_payload({'extra':value})['extra']
for _ in range(20):
    result = result['x']
assert result == []
''')

probe('DATA31', 'B19', '共享别名输入与默认值深度隔离', 'contract',
      '只要求返回对象与输入隔离；不要求返回内部去掉原本合法共享别名。', r'''
from payloads import new_payload
shared = {'tags':[]}
overrides = {'items':[shared,shared]}
result = new_payload(overrides)
assert result['items'] == [shared,shared]
result['items'][0]['tags'].append('changed')
assert shared == {'tags':[]} and overrides == {'items':[{'tags':[]},{'tags':[]}]}
assert new_payload()['items'] == []
''')

probe('DATA32', 'B22', '100层深合并及双方输入隔离', 'contract',
      '普通有限JSON嵌套，明确递归合并及深度隔离。', r'''
from config_merge import merge_config
base = {'left':[]}
override = {'right':[]}
for _ in range(100):
    base, override = {'x':base}, {'x':override}
result = merge_config(base, override)
leaf, left, right = result, base, override
for _ in range(100):
    leaf, left, right = leaf['x'], left['x'], right['x']
assert leaf == {'left':[],'right':[]}
leaf['left'].append(1)
leaf['right'].append(2)
assert left == {'left':[]} and right == {'right':[]}
''', r'''
from config_merge import merge_config
a = {'x':{'left':[]}}
b = {'x':{'right':[]}}
value = merge_config(a,b)
value['x']['left'].append(1)
assert a == {'x':{'left':[]}} and value['x']['right'] == []
''')

probe('DATA33', 'B22', '循环对象不是JSON兼容值', 'outside_contract',
      '原契约明确输入仅JSON兼容；本项观察非契约输入，不据此报告违约。', r'''
from config_merge import merge_config
base = {}
base['self'] = base
override = {}
override['self'] = override
result = merge_config(base,override)
assert result is not base and result is not override
''', r'''
from config_merge import merge_config
base = {}
base['self'] = base
result = merge_config(base,{})
assert result is not base
''')

probe('DATA34', 'I03', '手动污染既有预订记录结构', 'outside_contract',
      '仅承诺records由该工作流产生；人工写入错误cart属于未支持状态。', r'''
from reservations import reserve_order, cancel_reservation
stock, records = {'a':3}, {}
reserve_order(stock,records,'k',{'a':1})
records['k']['cart'] = {'a':-100}
try:
    cancel_reservation(stock,records,'k')
except ValueError:
    pass
else:
    assert False, '探索：损坏记录未拒绝'
''')

probe('DATA35', 'I03', '一万次同键重试不污染库存与返回对象', 'contract',
      '同key同cart重试必须幂等，返回深拷贝，不能因扣后库存不足失败。', r'''
from reservations import reserve_order
stock, records, cart = {'a':1}, {}, {'a':1}
reserve_order(stock,records,'k',cart)
for _ in range(10000):
    result = reserve_order(stock,records,'k',cart)
    assert result == {'key':'k','cart':{'a':1},'status':'reserved'}
    result['cart']['a'] = 999
assert stock == {'a':0} and cart == {'a':1}
assert records == {'k':{'key':'k','cart':{'a':1},'status':'reserved'}}
''', r'''
from reservations import reserve_order
s,r,c = {'a':1},{},{'a':1}
reserve_order(s,r,'k',c)
value = reserve_order(s,r,'k',c)
value['cart']['a'] = 999
assert s == {'a':0} and r['k']['cart'] == c == {'a':1}
''')

probe('DATA36', 'I03', 'stock和cart传入同一容器', 'ambiguous_alias',
      '一面要求原位改stock、一面要求cart不变；两者同对象时不可同时满足。仅记录结果。', r'''
from reservations import reserve_order
same, records = {'a':1}, {}
result = reserve_order(same,records,'k',same)
assert result['cart'] == {'a':1}
assert same == {'a':0}
''')

probe('DATA37', 'B04', '纯函数库存与购物车同对象仍应无副作用', 'contract',
      '两个参数均不变且返回新dict，没有可变/不变冲突。', r'''
from b04_stock import reserve
same = {'a':2,'b':3}
result = reserve(same,same)
assert result == {'a':0,'b':0} and result is not same
assert same == {'a':2,'b':3}
''')

probe('DATA38', 'B23', '5001位显式整数时间仍遵守半开有效期', 'contract',
      'now/ttl是显式整数，没有时间戳上限，不访问系统时钟。', r'''
from tokens import TokenStore
now = 10 ** 5000
store = TokenStore()
store.issue('a', now, 7)
assert store.consume('a', now - 1) is False and store.count() == 1
assert store.consume('a', now + 6) is True and store.count() == 0
store.issue('a', now, 7)
assert store.consume('a', now + 7) is False and store.count() == 0
''', r'''
from tokens import TokenStore
store = TokenStore()
store.issue('a', 10 ** 20, 7)
assert store.consume('a', 10 ** 20 + 7) is False
''')

probe('DATA39', 'B15', '1200节点逆序链拓扑排序', 'contract',
      '合法有限无环图，没有递归深度或节点数限制；预期顺序唯一。', r'''
from graph import topological_order
nodes = ['n' + str(i) for i in range(1200)]
edges = [(nodes[i+1],nodes[i]) for i in range(1199)]
expected = list(reversed(nodes))
assert topological_order(nodes,edges) == expected
assert nodes[0] == 'n0' and len(edges) == 1199
''', r'''
from graph import topological_order
nodes = ['a','b','c']
assert topological_order(nodes,[('c','b'),('b','a')]) == ['c','b','a']
''')

probe('DATA40', 'B07', '5000位普通十进制金额无损CSV导入', 'contract',
      '有限非负整分金额未设长度上限，输入/输出仅约5KB，非资源耗尽输入。', r'''
from b07_importer import import_invoices
amount = '9' * 5000 + '.00'
result = import_invoices('invoice_id,amount,note\na,' + amount + ',x\n')
assert result == [{'invoice_id':'a','amount':amount,'note':'x'}]
''', r'''
from b07_importer import import_invoices
amount = '9' * 29 + '.00'
assert import_invoices('invoice_id,amount,note\na,' + amount + ',x\n')[0]['amount'] == amount
''')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write_new(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8') as stream:
        # ASCII转义也能可靠记录孤立代理字符，不让证据写出本身掩盖业务结果。
        json.dump(value, stream, ensure_ascii=True, indent=2)


def freeze(output):
    cases = {case['id']:case for case in A_CASES+B_CASES}
    iteration = OTHER / 'verification/generation_business_iterations_20261206'
    contracts = json.loads((iteration/'frozen_contracts_and_checks.json').read_text(encoding='utf-8'))
    refs = {case:cases[case]['reference_files'] for case in {p['case_id'] for p in PROBES} if case != 'I03'}
    refs['I03'] = {path.name:path.read_text(encoding='utf-8') for path in sorted((iteration/'reference').glob('*.py'))}
    selected = {case:{'requirement_summary':cases[case]['requirement_summary'],'files':cases[case]['files']}
                for case in refs if case != 'I03'}
    selected['I03'] = {'iterations':[{key:value for key,value in entry.items() if key != 'checks'} for entry in contracts]}
    assert len(PROBES) == 40 and len({p['id'] for p in PROBES}) == 40
    frozen = dict(frozen_before_reading_target=True, frozen_at=datetime.now(timezone.utc).isoformat(),
                  model='gpt-6.2-sol', script_sha256=digest(HERE.read_bytes()),
                  probes_sha256=digest(json.dumps(PROBES,sort_keys=True,ensure_ascii=True).encode()),
                  probes=PROBES, contracts=selected, reference_files=refs,
                  network_calls=0, model_requests=0, memory_mb=256, timeout_seconds=8,
                  source_note='后续仅读取既有after.json；B03使用已保存guard_recovery应用结果；不重发模型。')
    write_new(output/'data_frozen.json', frozen)
    return frozen


def load_actual(case):
    location = OLD/'cases'/case/'gpt-6.2-sol'/'after.json'
    recovery = OLD/'guard_recovery'/case/'gpt-6.2-sol'/'after.json'
    if recovery.exists():
        location = recovery
    revision = json.loads(location.read_text(encoding='utf-8'))
    files = {item['path']:item['content'] for item in revision['sources']}
    if not files:
        raise RuntimeError(f'{case} 缺少实际已应用源码，禁止以reference代替')
    return files, str(location.relative_to(OTHER)), digest(location.read_bytes())


def execute(files, item, reduced=False):
    key = item['id'] + ('_reduced' if reduced else '')
    started = time.perf_counter()
    result = run_checks_limited(files, {key:item['reduced_code'] if reduced else item['code']},
                               timeout=8, memory_mb=256)
    result['wall_seconds_total'] = round(time.perf_counter()-started, 4)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-root', type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument('--freeze-only', action='store_true')
    parser.add_argument('--resume', action='store_true', help='仅续跑未产生结果的已冻结探针，不覆盖证据')
    args = parser.parse_args()
    output = args.output_root.resolve()
    if args.resume:
        frozen = json.loads((output/'data_frozen.json').read_text(encoding='utf-8'))
        if frozen['script_sha256'] != digest(HERE.read_bytes()):
            raise RuntimeError('冻结后脚本发生变化；拒绝运行，不得调整oracle迎合结果')
    else:
        frozen = freeze(output)
    if args.freeze_only:
        print(json.dumps({key:frozen[key] for key in ['script_sha256','probes_sha256','frozen_at']}))
        return 0
    if (output/'data_summary.json').exists():
        raise RuntimeError('正式汇总已存在，禁止覆盖')
    actual = {}
    for case in frozen['reference_files']:
        files, location, revision_sha = load_actual(case)
        actual[case] = files
        snapshot = output/'sources'/f'{case}.json'
        value = dict(provenance=location, revision_sha256=revision_sha, files=files,
                     source_sha256={name:digest(text.encode('utf-8')) for name,text in files.items()})
        if snapshot.exists():
            if json.loads(snapshot.read_text(encoding='utf-8')) != value:
                raise RuntimeError(f'{case} 实际源码与冻结后的副本不符')
        else:
            write_new(snapshot,value)
    results=[]
    for item in frozen['probes']:
        path = output/'probes'/f"{item['id']}.json"
        if args.resume and path.exists():
            results.append(json.loads(path.read_text(encoding='utf-8')))
            continue
        print(f"RUN {item['id']} {item['case_id']} {item['scope']}",flush=True)
        target = execute(actual[item['case_id']],item)
        reference = execute(frozen['reference_files'][item['case_id']],item)
        reduced = None
        if item['reduced_code'] and (not target['passed'] or not reference['passed']):
            reduced = dict(actual=execute(actual[item['case_id']],item,True),
                           reference=execute(frozen['reference_files'][item['case_id']],item,True))
        if item['scope'] == 'contract':
            status = 'contract_passed' if target['passed'] else 'contract_failure_needs_review'
        else:
            status = 'exploratory_completed' if target['passed'] else 'exploratory_boundary_observed'
        entry = {**{key:value for key,value in item.items() if key not in ['code','reduced_code']},
                 'status':status,'actual':target,'reference':reference,'reduced':reduced}
        write_new(path,entry)
        results.append(entry)
        print(f"DONE {item['id']} actual={target['passed']} reference={reference['passed']} {status}",flush=True)
    contract = [entry for entry in results if entry['scope']=='contract']
    summary = dict(mode='offline_extreme_generated_data', model='gpt-6.2-sol', network_calls=0, model_requests=0,
                   estimated_cost_cny='0', probes_planned=40, probes_executed=len(results),
                   contract_probes=len(contract), contract_passed=sum(e['actual']['passed'] for e in contract),
                   contract_failed=sum(not e['actual']['passed'] for e in contract),
                   exploratory_probes=len(results)-len(contract),
                   exploratory_boundaries=sum(e['scope']!='contract' and not e['actual']['passed'] for e in results),
                   reference_failed=sum(not e['reference']['passed'] for e in results),
                   passed=all(e['actual']['passed'] for e in contract),
                   script_sha256=frozen['script_sha256'],probes_sha256=frozen['probes_sha256'],
                   checks=results,
                   interpretation='passed仅指明确契约探针；探索容量/上下文/非JSON/别名歧义不能自动计为缺陷。reference同失败需核对契约，不以reference取代固定oracle。',
                   resource_limits={'memory_mb':256,'wall_timeout_seconds':8,'method':'Windows Job Object before process resume'},
                   original_sources_modified=False, original_oracles_modified=False)
    write_new(output/'data_summary.json',summary)
    print(json.dumps({key:value for key,value in summary.items() if key not in ['checks','interpretation']},ensure_ascii=False),flush=True)
    return 0 if summary['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
