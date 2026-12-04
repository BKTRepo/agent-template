#!/usr/bin/env python3
"""Normalize bank Skill eval cases from JSON, CSV, or XLSX into skill-creator evals.json.

CSV/XLSX columns: id, prompt, expected_output, skill_type, expectations, scenario_tags,
criticality, source_refs. List columns accept JSON arrays or semicolon-separated values.
"""
import argparse, csv, json, pathlib, sys

ALLOWED = {
 "test_case_generation","api_automation","ui_automation","sql_generation",
 "test_data_generation","test_analysis_troubleshooting","test_report",
 "testing_knowledge_qa","other"
}
def parse_list(v):
    if v is None or v == "": return []
    if isinstance(v, list): return v
    s=str(v).strip()
    if not s: return []
    try:
        x=json.loads(s)
        if isinstance(x,list): return x
    except Exception: pass
    return [x.strip() for x in s.split(";") if x.strip()]

def read_rows(path):
    ext=path.suffix.lower()
    if ext==".json":
        obj=json.loads(path.read_text(encoding="utf-8-sig"))
        return obj.get("evals",obj) if isinstance(obj,dict) else obj, obj.get("skill_name","bank-test-skill") if isinstance(obj,dict) else "bank-test-skill"
    if ext==".csv":
        with path.open(encoding="utf-8-sig",newline="") as f: return list(csv.DictReader(f)), "bank-test-skill"
    if ext in (".xlsx",".xlsm"):
        try: from openpyxl import load_workbook
        except ImportError: raise SystemExit("读取 XLSX 需要安装 openpyxl：pip install openpyxl")
        wb=load_workbook(path,data_only=True,read_only=True)
        ws=wb.active
        rows=list(ws.values)
        if not rows: return [],"bank-test-skill"
        headers=[str(x).strip() if x is not None else "" for x in rows[0]]
        return [dict(zip(headers,r)) for r in rows[1:] if any(x is not None for x in r)],"bank-test-skill"
    raise SystemExit("仅支持 .json、.csv、.xlsx、.xlsm")

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("input")
    ap.add_argument("-o","--output",default="evals/evals.json")
    ap.add_argument("--skill-name")
    ap.add_argument("--default-skill-type",default="other",choices=sorted(ALLOWED))
    args=ap.parse_args()
    src=pathlib.Path(args.input)
    rows, detected_name=read_rows(src)
    out=[]
    for idx,row in enumerate(rows,1):
        if not isinstance(row,dict): raise SystemExit(f"第 {idx} 条不是对象")
        prompt=str(row.get("prompt") or "").strip()
        if not prompt: raise SystemExit(f"第 {idx} 条缺少 prompt")
        st=str(row.get("skill_type") or args.default_skill_type).strip()
        if st not in ALLOWED: raise SystemExit(f"第 {idx} 条 skill_type 不合法：{st}")
        expectations=parse_list(row.get("expectations"))
        item={
          "id":int(row.get("id") or idx),
          "prompt":prompt,
          "expected_output":str(row.get("expected_output") or ""),
          "expectations":expectations,
          "skill_type":st,
          "scenario_tags":parse_list(row.get("scenario_tags")),
          "criticality":str(row.get("criticality") or "medium"),
          "source_refs":parse_list(row.get("source_refs"))
        }
        files=parse_list(row.get("files"))
        if files: item["files"]=files
        out.append(item)
    result={"skill_name":args.skill_name or detected_name,"evals":out}
    dest=pathlib.Path(args.output); dest.parent.mkdir(parents=True,exist_ok=True)
    dest.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(f"已标准化 {len(out)} 条评测用例 -> {dest}")
    print("提示：请人工复核业务规则来源、敏感数据及每条 expectation 的可验证性。")
if __name__=="__main__": main()
