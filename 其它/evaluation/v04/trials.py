"""Generate anonymous human review tasks and two independent answer score sheets."""
import argparse
import csv
import json
from pathlib import Path
import random
import statistics

from bench import BASE, RESULTS, cases, projects, read, verify, write

TRIAL=BASE/"trial"
SEALED=BASE/"sealed"
SEED=11042026
RUBRIC={"facts_0_30":30,"call_flow_0_20":20,"variables_conditions_0_20":20,
        "readability_0_20":20,"evidence_limits_0_10":10}


def csv_write(path,fields,rows):
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open("w",newline="",encoding="utf-8-sig") as f:
        w=csv.DictWriter(f,fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def render_tasks(entries, participant):
    """The participant file only contains their own randomized sequence and source copies."""
    template=(BASE/"trial_template.html").read_text("utf-8")
    raw=json.dumps(entries,ensure_ascii=False).replace("<","\\u003c")
    return template.replace("__TRIAL_DATA__",raw).replace("__PARTICIPANT__",participant)


def tasks():
    samples=read(SEALED/"human_cases.json")
    sources=projects()
    orders={}
    # Within each project/truth stratum, one task goes to each presentation.
    rng=random.Random(SEED)
    groups={}
    for v in samples:
        groups.setdefault((v["project"],v["truth"]),[]).append(v["id"])
    paired=set()
    for pair in groups.values():
        rng.shuffle(pair)
        paired.add(pair[0])
    TRIAL.mkdir(exist_ok=True)
    for index in range(6):
        participant=f"P{index+1}"
        entries=[]
        # Alternate the presentation order, with opposite first condition for P2.
        buckets={False:[],True:[]}
        for case in samples:
            dual=(case["id"] in paired) != bool(index%2)
            buckets[dual].append(case)
        for pool in buckets.values(): rng.shuffle(pool)
        mapping={}
        for i in range(len(samples)):
            dual=bool((i+index)%2)
            case=buckets[dual].pop()
            files=dict(sources[case["project"]])
            path,line=case["primary"]
            if case["replacement"]:
                old,new=case["replacement"]
                rows=files[path].splitlines()
                assert old in rows[line-1],case["id"]
                rows[line-1]=rows[line-1].replace(old,new,1)
                files[path]="\n".join(rows)
            opaque=f"R{rng.getrandbits(40):010x}"
            mapping[opaque]={"case":case["id"],"dual":dual,"truth":case["truth"]}
            entries.append({"code":opaque,"opinion":case["opinion"],"files":files,
                            "primary":case["primary"],"related":case["secondary"] if dual else None})
        (TRIAL/f"{participant}.html").write_text(render_tasks(entries,participant),"utf-8")
        orders[participant]=mapping
    # Source copyright notices travel with each HTML trial folder.
    from zipfile import ZipFile
    with ZipFile(BASE/"sources.zip") as z:
        for n in {v["project"] for v in samples}:
            (TRIAL/(n+"-LICENSE.txt")).write_bytes(z.read(n+"/LICENSE.txt"))
    write(SEALED/"trial_mapping.json",orders)


def answers():
    rows=read(RESULTS/"holdout-online.json")
    gold={c["id"]:c for c in cases("holdout")}
    rng=random.Random(SEED)
    fields=["blind_id","question","reference_key","required_lines","model_answer","cited_lines",
            "correctness_0_1_2","evidence_0_1_2",*RUBRIC,"reason"]
    items=[]
    mapping={}
    for r in rows:
        output=r.get("model",{}).get("output",{})
        answer=r.get("document") or output.get("answer") or "（本题未生成答复）"
        c=gold[r["case"]]
        bid=f"A{rng.getrandbits(48):012x}"
        mapping[bid]=[r["case"],r["mode"]]
        # Do not include any retrieval reasons or condition signatures.
        items.append(dict(blind_id=bid,question=c["question"],reference_key=c["key"],
                          required_lines=" / ".join(f"{s['path']}:{s['start_line']}-{s['end_line']}" for s in c["required"]),
                          model_answer=answer,cited_lines=json.dumps(output.get("citations",[]),ensure_ascii=False) if output else "",
                          correctness_0_1_2="",evidence_0_1_2="",reason=""))
    for rater in ("A","B"):
        rng.shuffle(items)
        csv_write(TRIAL/f"answer-rater-{rater}.csv",fields,items)
    write(SEALED/"answer_mapping.json",mapping)


def packages():
    from zipfile import ZipFile, ZIP_DEFLATED
    folder=BASE/"发放材料"
    folder.mkdir(exist_ok=True)
    with ZipFile(folder/"同学试用包.zip","w",ZIP_DEFLATED) as archive:
        for path in sorted([*TRIAL.glob("P?.html"),*TRIAL.glob("*-LICENSE.txt")]):
            archive.write(path,path.name)
        archive.writestr("先读我.txt","组织者按报名顺序给4至6人分配P1到P6，每人只打开本人编号的网页，优先安排4或6名。每个网页的次序不同。请先把文件全部解压，再用浏览器打开，无需联网或安装软件。\n独立判断每条意见是否成立，写下理由。请按日常阅读习惯浏览并一次做完8道题，遇到不确定可选“不确定”。请勿看别人的页面、刷新、询问答案或使用AI。页面在每题开始时计时；若有中断请另外备注。最后点下载，将自己编号的JSON文件单独交给组织者。无需提供姓名或账号。随附两份源码授权文件。")
    with ZipFile(folder/"独立评分包.zip","w",ZIP_DEFLATED) as archive:
        for path in sorted(TRIAL.glob("answer-rater-*.csv")):
            archive.write(path,path.name)
        with ZipFile(BASE/"sources.zip") as source:
            for name in source.namelist():
                if name.partition("/")[0] in {"colorama","iniconfig"}:
                    archive.writestr("冻结源码/"+name,source.read(name))
        archive.writestr("评分说明.txt","组织者分别将A表、B表和同一份冻结源码给两位评分者。每人独立完成本人的表，无需查看另一份。每表有120行，按匿名号对应。先读问题、答案要点、必要位置和实际输出，在源码上核对引文。源码位于冻结源码下两个同名项目的内层目录，路径与表格一致。\ncorrectness 栏填0/1/2，依次为答错或无答、部分正确、正确且涵盖主要条件。evidence 栏填0/1/2，依次为无有效依据、部分支持、足以支持关键主张。查看原文内链接或引文栏，允许其他能证明同一结论的位置。空答两项均记0。reason 填一句具体依据。\n开题的另五栏依次为事实准确30、调用流程20、变量及条件20、初学者可读性20、证据与边界10；需要对比100分时，两位先约定同一批适用题，再分别独立打分。该题不考察的维度留空并在理由解释，五项齐全才求总分。保存为CSV UTF-8，保留匿名ID和列名，单独交给组织者。")


def summary():
    rewrites=read(RESULTS/"rewrites.json")
    rows=read(RESULTS/"holdout-online.json")
    compiled={}
    def stats(records):
        used=[x["usage"] for x in records if x.get("usage") and x["usage"]["actual"]]
        known=sum(float(x["estimated_cost_cny"]) for x in used)
        return {"attempted":len(records),"ok":sum(x.get("status")=="ok" for x in records),
                "usage_known":len(used),"prompt_tokens":sum(x["prompt_tokens"] for x in used),
                "output_tokens":sum(x["completion_tokens"] for x in used),
                "estimated_cny_for_known_usage":round(known,8),
                "reserved_including_unknown_cny":round(sum(float(x["budget_accounted_cny"]) for x in records),8),
                "median_request_s":round(statistics.median(x["seconds"] for x in records),3) if records else None}
    for mode in ("static","fixed","keyword","hybrid","rewritten","full"):
        part=[r for r in rows if r["mode"]==mode]
        sent=[r["model"] for r in part if "model" in r]
        checks=[r["citation_check"] for r in part if "citation_check" in r]
        scorable=[r["hit_at_5"] for r in part if r.get("hit_at_5") is not None]
        cover=[r["all_key_lines"] for r in part if r.get("all_key_lines") is not None]
        compiled[mode]={"scheduled":len(part),"hit_at_5":[sum(scorable),len(scorable)] if scorable else None,
            "all_key_lines":[sum(cover),len(cover)] if cover else None,
            "local_median_ms":statistics.median([r["local_ms"] for r in part if "local_ms" in r]),
            "source_line_citations_within_sent_range":[sum(x["in_sent_source"] for x in checks),sum(x["listed"] for x in checks)],
            "generation":stats(sent),"skipped":[r["case"] for r in part if "skipped" in r]}
    lookup={(r["case"],r["mode"]):r for r in rows}
    pairs=[]
    for c in cases("holdout"):
        key=c["id"]; a=lookup[key,"hybrid"]; b=lookup[key,"rewritten"]
        pairs.append({"id":key,"project":c["project"],"raw_all":a.get("all_key_lines"),"expanded_all":b.get("all_key_lines"),
                      "raw_hit":a.get("hit_at_5"),"expanded_hit":b.get("hit_at_5"),"rewrite_seconds":rewrites[key]["seconds"]})
    allcalls=list(rewrites.values())+[r["model"] for r in rows if "model" in r]
    pair_counts={}
    for label,left,right in [("all_key_lines","raw_all","expanded_all"),("hit_at_5","raw_hit","expanded_hit")]:
        scored=[r for r in pairs if isinstance(r[left],bool) and isinstance(r[right],bool)]
        pair_counts[label]={"n":len(scored),"gained":sum(not r[left] and r[right] for r in scored),
                            "lost":sum(r[left] and not r[right] for r in scored),
                            "unchanged":sum(r[left]==r[right] for r in scored)}
    wall=[r["rewrite_seconds"]+lookup[r["id"],"rewritten"].get("local_ms",0)/1000 for r in pairs]
    compiled["rewritten"]["median_search_with_rewrite_seconds"]=round(statistics.median(wall),3)
    write(RESULTS/"summary.json",{"conditions":compiled,"rewrites":stats(list(rewrites.values())),"paired":pairs,
               "paired_counts":pair_counts,"total":stats(allcalls),"human_quality":"waiting for independent raters","human_review_trial":"waiting for participants"})


def score_review(files):
    mapping=read(SEALED/"trial_mapping.json")
    trials={}
    for file in files:
        data=read(Path(file))
        person=data["participant"]
        if person in trials or person not in mapping: raise ValueError("参与者编号不在试用表内或重复")
        answers=data["answers"]
        if len(answers)!=8 or {a["code"] for a in answers}!=set(mapping[person]):
            raise ValueError("试用包未完整填写")
        measures={}
        for row in answers:
            truth=mapping[person][row["code"]]
            label="dual" if truth["dual"] else "primary"
            if row["judgement"] not in ("成立","误报","不确定") or not (0 < row["seconds"] < 86400):
                raise ValueError("不识别的判定或耗时")
            correct=row["judgement"]==("成立" if truth["truth"] else "误报")
            measures.setdefault(label,[]).append((correct,row["seconds"]))
            measures.setdefault(label+("_true" if truth["truth"] else "_false_alarm"),[]).append((correct,row["seconds"]))
        trials[person]={k:{"correct":sum(x[0] for x in v),"n":len(v),"median_seconds":statistics.median(x[1] for x in v)} for k,v in measures.items()}
    if not 4<=len(trials)<=6: raise ValueError("需要4至6名独立参与者")
    write(RESULTS/"observed-review-trial.json",trials)


def score_answers(files):
    from collections import defaultdict
    mapping=read(SEALED/"answer_mapping.json")
    by_rater=[]
    for file in files:
        with Path(file).open(encoding="utf-8-sig",newline="") as f:
            rows=list(csv.DictReader(f))
        if len(rows)!=len(mapping) or {r["blind_id"] for r in rows}!=set(mapping):raise ValueError("评分表不全")
        values={}
        for row in rows:
            specialty=[int(row["correctness_0_1_2"]),int(row["evidence_0_1_2"])]
            if any(x not in (0,1,2) for x in specialty): raise ValueError("专项评分必须为0、1或2")
            full=[int(row[key]) if row.get(key,"").strip() else None for key in RUBRIC]
            if any(v is not None and not 0<=v<=cap for v,cap in zip(full,RUBRIC.values())):
                raise ValueError("开题分项超过满分")
            values[row["blind_id"]]=specialty+full+[sum(full) if None not in full else None]
        by_rater.append(values)
    merged=defaultdict(list)
    for bid,(_,mode) in mapping.items():
        merged[mode].append({"blind_id":bid,"scores":[r[bid] for r in by_rater]})
    stats={}
    for mode,rows in merged.items():
        stats[mode]={}
        for dimension,j in (("correctness",0),("evidence",1)):
            stats[mode][dimension]={
                "rated_answers":len(rows),
                "rater_A_counts_0_1_2":[sum(r["scores"][0][j]==v for r in rows) for v in range(3)],
                "rater_B_counts_0_1_2":[sum(r["scores"][1][j]==v for r in rows) for v in range(3)],
                "same_rating":sum(r["scores"][0][j]==r["scores"][1][j] for r in rows)}
        for i,rater in enumerate(("A","B")):
            totals=[r["scores"][i][-1] for r in rows if r["scores"][i][-1] is not None]
            stats[mode]["proposal_rubric_"+rater]={"n_with_all_dimensions":len(totals),
                    "mean_out_of_100":statistics.mean(totals) if totals else None}
    write(RESULTS/"observed-answer-quality.json",{"summary":stats,"paired_ratings":dict(merged)})


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("action",choices=["tasks","answers","packages","summary","score-review","score-answers"])
    p.add_argument("files",nargs="*")
    args=p.parse_args();verify()
    if args.action.startswith("score-"):
        n=len(args.files)
        if args.action=="score-review" and not 4<=n<=6:p.error("请给出4至6份参与者记录")
        if args.action=="score-answers" and n!=2:p.error("请给出两份独立评分")
        if len({Path(file).resolve() for file in args.files})!=n:p.error("不能重复交同一文件")
        (score_review if args.action=="score-review" else score_answers)(args.files)
    else: {"tasks":tasks,"answers":answers,"packages":packages,"summary":summary}[args.action]()

