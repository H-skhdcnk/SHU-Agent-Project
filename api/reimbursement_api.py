"""校园财务报销 API：以同目录 mock_data.csv 作为持久化数据源。"""

import csv
import re
import time
from pathlib import Path
from threading import RLock

import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

app = FastAPI(
    title="校园财务报销接口",
    description="从 CSV 查询报销记录，并将提交和修改持久化到 CSV。",
    version="3.0.0",
)

DATA_FILE = Path(__file__).resolve().with_name("mock_data.csv")
CSV_FIELDS = ["报销单号", "学号", "金额", "事由", "当前状态"]
DATA_LOCK = RLock()


class ReimbursementRequest(BaseModel):
    student_id: str = Field(..., description="学生学号")
    amount: str = Field(..., description="查询金额（元）")


class SubmitRequest(BaseModel):
    student_id: str
    amount: str
    reason: str


class UpdateRequest(BaseModel):
    apply_id: str = Field(..., description="报销单号")
    new_amount: str = Field(..., description="修改后的金额")


def read_records():
    """读取 CSV，兼容带 BOM 的 UTF-8 文件。"""
    if not DATA_FILE.exists():
        raise HTTPException(status_code=500, detail=f"数据文件不存在：{DATA_FILE}")
    try:
        with DATA_FILE.open("r", newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            missing = set(CSV_FIELDS) - set(reader.fieldnames or [])
            if missing:
                raise HTTPException(status_code=500, detail=f"CSV 缺少列：{', '.join(sorted(missing))}")
            return [{key: (row.get(key) or "").strip() for key in CSV_FIELDS} for row in reader]
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=500, detail="CSV 必须使用 UTF-8 编码。") from exc


def write_records(records):
    """写到临时文件后替换原文件，避免写入中断造成 CSV 损坏。"""
    temp_file = DATA_FILE.with_suffix(".csv.tmp")
    with temp_file.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(records)
    temp_file.replace(DATA_FILE)


def parse_amount(value: str) -> float:
    match = re.search(r"\d+(?:\.\d+)?", value.replace(",", ""))
    if not match:
        raise HTTPException(status_code=400, detail="请输入有效金额。")
    amount = float(match.group())
    if amount <= 0:
        raise HTTPException(status_code=400, detail="报销金额必须大于 0 元。")
    return amount


def clean_student_id(value: str) -> str:
    match = re.search(r"\d{9,}", value)
    return match.group() if match else value.strip()


@app.post("/api/reimbursement/status", summary="按学号查询报销记录")
def check_reimbursement(req: ReimbursementRequest):
    amount = parse_amount(req.amount)
    student_id = clean_student_id(req.student_id)
    records = read_records()
    matches = [r for r in records if r["学号"] == student_id]
    if not matches:
        return {"code": 404, "status": "Not Found", "message": f"未查询到学号 {student_id} 的报销记录。"}
    data = [{
        "apply_id": r["报销单号"], "student_id": r["学号"],
        "amount": float(r["金额"]), "reason": r["事由"], "status": r["当前状态"],
    } for r in matches]
    return {"code": 200, "status": "Success", "student_id": student_id,
            "query_amount": amount, "total": len(data), "data": data}


@app.post("/api/reimbursement/submit", summary="提交新的报销申请")
def submit_reimbursement(req: SubmitRequest):
    amount = parse_amount(req.amount)
    student_id = clean_student_id(req.student_id)
    if not req.reason.strip():
        raise HTTPException(status_code=400, detail="报销事由不能为空。")
    with DATA_LOCK:
        records = read_records()
        existing_ids = {r["报销单号"] for r in records}
        while True:
            apply_id = f"BX{time.time_ns()}"
            if apply_id not in existing_ids:
                break
        record = {"报销单号": apply_id, "学号": student_id, "金额": f"{amount:.2f}",
                  "事由": req.reason.strip(), "当前状态": "已提交，待初审"}
        records.append(record)
        write_records(records)
    return {"code": 200, "status": "Success", "message": "报销申请已提交。", "apply_id": apply_id}


@app.post("/api/reimbursement/update", summary="修改已提交报销单的金额")
def update_reimbursement(req: UpdateRequest):
    amount = parse_amount(req.new_amount)
    with DATA_LOCK:
        records = read_records()
        record = next((r for r in records if r["报销单号"] == req.apply_id.strip()), None)
        if record is None:
            raise HTTPException(status_code=404, detail=f"未找到报销单 {req.apply_id}。")
        record["金额"] = f"{amount:.2f}"
        record["当前状态"] = "金额已修改，重新审核"
        write_records(records)
    return {"code": 200, "status": "Success", "message": f"报销单 {req.apply_id} 已修改。", "data": record}


@app.get("/api/reimbursement/all", summary="查看所有报销记录")
def get_all_records():
    records = read_records()
    return {"code": 200, "total": len(records), "data": records}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)
