"""Frozen ReviewDesk evaluation. Online stages require an explicit command."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import random
import sqlite3
import sys
from tempfile import TemporaryDirectory
import time
from zipfile import ZipFile

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE.parents[2] / "后端功能"))

from reviewdesk.api import ApiError, DeepSeekClient, estimate_cost
from reviewdesk.context import estimate_tokens, source_lines
from reviewdesk.knowledge import KnowledgeStore
from reviewdesk.languages import get_adapter
from reviewdesk.manual_ai import prepare_context
from reviewdesk.manual_scope import build_summary
from reviewdesk.project_sources import prepare_uploaded_sources
from reviewdesk.query_rewrite import preview_query, rewrite_query
from reviewdesk.query_rewrite import PROMPT as REWRITE_PROMPT
from reviewdesk.storage import CredentialStore

RESULTS = BASE / "results"
LEDGER = RESULTS / "ledger.sqlite"
PROMPT = ('基于随附源码回答 user_focus 的问题。只返回 JSON：{"answer":"简短中文答案",'
          '"citations":[{"path":"文件路径","line":实际支持答案的行号}]}。'
          '源码不足时明确列出不确定之处，禁止编造路径或行号。')
MODEL = "deepseek-flash"
MAX_OUTPUT = 700
CAP = Decimal("3.88")
BUDGET = 6000
FULL_CAP = 64000


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def verify():
    for name, expected in read(BASE / "COMMITMENT.json").items():
        if hashlib.sha256((BASE / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"冻结材料已变化：{name}")


def cases(split):
    return read(BASE / ("sealed/holdout.json" if split == "holdout" else "development.json"))


def projects():
    contents = {}
    with ZipFile(BASE / "sources.zip") as archive:
        for name, hashes in read(BASE / "sources.json")["sources"].items():
            files = {}
            for path, expected in hashes.items():
                raw = archive.read(name + "/" + path)
                assert hashlib.sha256(raw).hexdigest() == expected
                files[path] = raw.decode("utf-8")
            contents[name] = files
    return contents


def index(store, name, files):
    sources, _ = prepare_uploaded_sources([{"path": p, "content": v} for p,v in files.items()])
    program = get_adapter("python").analyze(sources)
    from reviewdesk.analysis import analyze_sources
    program["findings"] = [asdict(f) for f in analyze_sources(sources).findings]
    revision = store.get_revision(store.save_revision(name, sources, program)["revision_id"])
    revision["findings"] = program["findings"]
    return revision


def coverage(ranges, required):
    def present(p, n):
        return any(item["path"] == p and item["start_line"] <= n <= item["end_line"] for item in ranges)
    return all(present(span["path"], n) for span in required
               for n in range(span["start_line"], span["end_line"] + 1))


def full_context(revision, query):
    """Standalone high-budget reference; never run whole files through the top-k window selector."""
    files=[(s["path"],source_lines(s["content"])) for s in revision["sources"] if s["content"]]
    prefix={"project":revision["project_name"],"revision_id":revision["fingerprint"][:32],
            "source_catalog":[{"path":p,"total_lines":len(lines)} for p,lines in files],
            "user_focus":query,"instruction":"静态源码快照，非实际执行结果。以下仅为预算内证据。"}
    blocks=[json.dumps(prefix,ensure_ascii=False)]
    evidence=[]
    for i,(path,lines) in enumerate(files,1):
        blocks.append(f'\n[E{i}] FILE {json.dumps(path,ensure_ascii=False)} L1-L{len(lines)}\n')
        blocks.extend(f"L{n}: {text}\n" for n,text in enumerate(lines,1))
        evidence.append({"id":f"E{i}","path":path,"start_line":1,"end_line":len(lines),"reason":"全文参照"})
    context="".join(blocks)
    return {"context":context,"estimated_tokens":estimate_tokens(context),"evidence":evidence}


def prepare(store, rev, case, mode, groups):
    query = case["question"]
    started = time.perf_counter()
    if mode == "static":
        return {"document":build_summary(rev), "local_ms":round((time.perf_counter()-started)*1000,2)}
    if mode == "full":
        data=full_context(rev,query)
        hits=data["evidence"]
        limit = FULL_CAP
        if data["estimated_tokens"]>limit:
            return {"skipped":"超出全文上限"}
    else:
        hits = store.search_grouped(rev["revision_id"], query, groups if mode=="rewritten" else [],
                                    limit=5, strategy="hybrid" if mode=="rewritten" else mode)
        limit = BUDGET
    if mode!="full" and hits:
        # Use the immutable input fingerprint as the printed version label. The
        # SQLite revision UUID is still required for search but changes on rebuild.
        printed = dict(rev, revision_id=rev["fingerprint"][:32])
        data = prepare_context(printed, hits, query, limit, targeted=True)
    elif not hits:
        # Product refuses to send when search returns no source; preserve a miss and zero calls.
        return {"skipped":"无检索证据", "hit_at_5":False, "all_key_lines":False,"local_ms":round((time.perf_counter()-started)*1000,2)}
    gold = case["required"]
    return {"context":data["context"], "budget_bytes":limit, "bytes":data["estimated_tokens"],
            "ranked":[{k:h[k] for k in ("path","start_line","end_line")} for h in hits],
            "evidence":data["evidence"], "all_key_lines":coverage(data["evidence"], gold),
            "hit_at_5":None if mode=="full" else any(coverage([h],[g]) for h in hits for g in gold),
            "local_ms":round((time.perf_counter()-started)*1000,2)}


def setup_ledger():
    RESULTS.mkdir(exist_ok=True)
    with closing(sqlite3.connect(LEDGER)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS calls (id TEXT PRIMARY KEY, reserved REAL, charged REAL, record TEXT)")
        db.commit()


def charged_call(identifier, upper, perform):
    """Reserve the entire upper bound before sending; previously started calls are never retried."""
    with closing(sqlite3.connect(LEDGER,timeout=15)) as db:
        db.execute("BEGIN IMMEDIATE")
        old = db.execute("SELECT record FROM calls WHERE id=?", (identifier,)).fetchone()
        if old:
            return json.loads(old[0]) if old[0] else {"status":"interrupted_unknown"}
        committed = db.execute("SELECT COALESCE(SUM(COALESCE(charged,reserved)),0) FROM calls").fetchone()[0]
        if Decimal(str(committed)) + upper > CAP:
            raise RuntimeError("整轮预留达到上限，未发送新请求")
        db.execute("INSERT INTO calls VALUES (?,?,NULL,NULL)", (identifier,float(upper)))
        db.commit()
        start = time.perf_counter()
        try:
            output, usage = perform()
            result = {"status":"ok","output":output}
        except ApiError as exc:
            usage = exc.usage
            result = {"status":"failed","kind":exc.kind}
        result["seconds"] = round(time.perf_counter()-start,3)
        result["usage"] = asdict(usage) if usage else None
        result["reservation_cny"] = str(upper)
        charged = Decimal(usage.estimated_cost_cny) if usage and usage.actual else upper
        result["budget_accounted_cny"] = str(charged)
        db.execute("UPDATE calls SET charged=?, record=? WHERE id=?", (float(charged),json.dumps(result),identifier))
        db.commit()
        return result


def budget_key():
    key=CredentialStore().get_key()
    status=DeepSeekClient(key).check_connection()
    if not status.get("is_available"):
        raise RuntimeError("余额不可用，未发送付费请求")
    return key


def rewrites(data):
    setup_ledger()
    key=budget_key()
    def run(item):
        preview=preview_query(item["question"], MODEL, str(CAP))
        first=BASE/"sealed/first_pass"
        prior_versions=read(first/"run_versions.json") if first.exists() else {}
        backend=BASE.parents[2]/"后端功能/reviewdesk"
        same=all(prior_versions.get(str((backend/(name+".py")).relative_to(BASE.parents[2])).replace("/","\\"))==
                 hashlib.sha256((backend/(name+".py")).read_bytes()).hexdigest()
                 for name in ("query_rewrite","context","api"))
        if same:
            result=dict(read(first/"rewrites.json")[item["id"]], reuse="first-pass same frozen query, model and rewrite code")
        else:
            digest=request_digest(REWRITE_PROMPT,preview["context"],preview["max_output_tokens"])
            result=charged_call(item["id"]+"/rewrite/"+digest,Decimal(preview["estimated_cost_cny"]),
                                lambda: rewrite_query(preview,key))
        return item["id"],result
    with ThreadPoolExecutor(4) as pool:
        write(RESULTS/"rewrites.json", dict(pool.map(run,data)))


def checked_citations(output, evidence):
    claims=output.get("citations",[])
    valid=[c for c in claims if isinstance(c,dict) and isinstance(c.get("path"),str)
           and type(c.get("line")) is int and any(e["path"]==c["path"] and
           e["start_line"]<=c["line"]<=e["end_line"] for e in evidence)]
    return {"listed":len(claims),"in_sent_source":len(valid)}


def request_digest(system,context,max_tokens):
    payload=[MODEL,system,context,max_tokens,False]
    return hashlib.sha256(json.dumps(payload,ensure_ascii=False).encode("utf8")).hexdigest()


def evaluate(data,split,online):
    key=budget_key() if online else None
    if online: setup_ledger()
    grouped=read(RESULTS/"rewrites.json") if (RESULTS/"rewrites.json").exists() else {}
    source=projects()
    rows=[]
    pending=[]
    with TemporaryDirectory() as directory:
        store=KnowledgeStore(Path(directory)/"index.db")
        revisions={p:index(store,p,source[p]) for p in sorted({c["project"] for c in data})}
        for case in data:
            rewrite=grouped.get(case["id"],{})
            for mode in ["static","fixed","keyword","hybrid","rewritten","full"]:
                ctx={"skipped":"无实际改写记录"} if mode=="rewritten" and rewrite.get("status")!="ok" else prepare(
                    store,revisions[case["project"]],case,mode,rewrite.get("output",[]))
                prompt=ctx.pop("context",None)
                row={"case":case["id"],"project":case["project"],"mode":mode,**ctx}
                rows.append(row)
                if prompt and online: pending.append((row,prompt))
    if online:
        random.Random(11042026).shuffle(pending)
        def answer(pair):
            row,context=pair
            upper=estimate_cost(MODEL,estimate_tokens(PROMPT+context)+128,MAX_OUTPUT,peak=True)
            row["request_sha256"]=request_digest(PROMPT,context,MAX_OUTPUT)
            result=charged_call(row["case"]+"/"+row["mode"]+"/"+row["request_sha256"],upper,
                                lambda: DeepSeekClient(key,timeout=60).complete(PROMPT,context,MODEL,MAX_OUTPUT,list_field="citations"))
            row["model"]=result
            if result["status"]=="ok":
                row["citation_check"]=checked_citations(result["output"],row["evidence"])
        with ThreadPoolExecutor(4) as pool: list(pool.map(answer,pending))
    suffix="online" if online else "offline"
    write(RESULTS/f"{split}-{suffix}.json",rows)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=["verify","offline","rewrite-live","answer-live"])
    parser.add_argument("--split",choices=["development","holdout"],default="development")
    args=parser.parse_args()
    verify()
    if args.action=="verify": print("冻结文件通过")
    elif args.action=="offline": evaluate(cases(args.split),args.split,False)
    elif args.split!="holdout": parser.error("在线仅允许冻结的两个公开项目")
    elif args.action=="rewrite-live": rewrites(cases(args.split))
    else: evaluate(cases(args.split),args.split,True)

