"""校园财务报销 API（SQLite 数据库升级版）：保留完整正则清洗、防御机制与全部接口规范。"""

import csv
import re
import sqlite3
import time
from pathlib import Path
from threading import RLock

import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

app = FastAPI(
    title="校园财务报销接口（SQLite数据库版）",
    description="从 SQLite 数据库查询报销记录，并将提交和修改持久化到数据库。",
    version="3.1.0",
)

BASE_DIR = Path(__file__).resolve().parent
DB_FILE = BASE_DIR / "reimbursement.db"
CSV_FILE = BASE_DIR / "mock_data.csv"
DATA_LOCK = RLock()


# ================= 1. 请求参数模型（严格保持原有字段名不变） =================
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


# ================= 2. SQLite 数据库连接与初始化 =================
def get_db_connection():
    """获取 SQLite 连接，开启 WAL 模式和超时等待以支持高并发抗干扰测试。"""
    conn = sqlite3.connect(DB_FILE, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def init_db():
    """初始化数据库表结构；若同目录存在 mock_data.csv 则自动迁移数据，否则写入默认测试数据。"""
    with DATA_LOCK:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS reimbursements (
                apply_id TEXT PRIMARY KEY,
                student_id TEXT NOT NULL,
                amount REAL NOT NULL,
                reason TEXT NOT NULL,
                status TEXT NOT NULL
            )
        """)

        # 检查表里是否已经有数据，避免每次重启重复插入
        cursor.execute("SELECT COUNT(*) FROM reimbursements")
        count = cursor.fetchone()[0]

        if count == 0:
            if CSV_FILE.exists():
                # 自动将队友原有的 mock_data.csv 数据迁移进 SQLite
                with CSV_FILE.open("r", newline="", encoding="utf-8-sig") as f:
                    reader = csv.DictReader(f)
                    rows_to_insert = []
                    for r in reader:
                        apply_id = (r.get("报销单号") or "").strip()
                        student_id = (r.get("学号") or "").strip()
                        amount_str = (r.get("金额") or "0").strip()
                        reason = (r.get("事由") or "").strip()
                        status = (r.get("当前状态") or "").strip()
                        if apply_id and student_id:
                            rows_to_insert.append((apply_id, student_id, float(amount_str), reason, status))
                    cursor.executemany(
                        "INSERT OR IGNORE INTO reimbursements (apply_id, student_id, amount, reason, status) VALUES (?, ?, ?, ?, ?)",
                        rows_to_insert,
                    )
            else:
                # 若本地没有 mock_data.csv，自动插入几条标准模拟数据方便测试
                default_records = [
                    ("BX20260001", "202400101", 150.00, "大创项目打印资料费", "审核通过，预计3个工作日内打款"),
                    ("BX20260002", "202400101", 320.50, "差旅调研高铁票", "财务初审中"),
                    ("BX20260003", "202400102", 80.00, "实验耗材采购", "缺少电子发票附件，待补充"),
                ]
                cursor.executemany(
                    "INSERT OR IGNORE INTO reimbursements (apply_id, student_id, amount, reason, status) VALUES (?, ?, ?, ?, ?)",
                    default_records,
                )

        conn.commit()
        conn.close()


# 启动时自动初始化 SQLite 数据库
init_db()


# ================= 3. 正则清洗与参数防御函数（完整保留队友逻辑） =================
def parse_amount(value: str) -> float:
    match = re.search(r"-?\d+(?:\.\d+)?", str(value).replace(",", ""))
    if not match:
        raise HTTPException(status_code=400, detail="请输入有效金额。")
    amount = float(match.group())
    if amount <= 0:
        raise HTTPException(status_code=400, detail="报销金额必须大于 0 元。")
    return amount


def clean_student_id(value: str) -> str:
    match = re.search(r"\d{9,}", str(value))
    return match.group() if match else str(value).strip()


# ================= 4. 四个核心接口（路径与返回格式与队友版 100% 一致） =================
@app.post("/api/reimbursement/status", summary="按学号查询报销记录")
def check_reimbursement(req: ReimbursementRequest):
    amount = parse_amount(req.amount)
    student_id = clean_student_id(req.student_id)

    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT apply_id, student_id, amount, reason, status FROM reimbursements WHERE student_id = ?",
        (student_id,),
    )
    rows = cursor.fetchall()
    conn.close()

    if not rows:
        return {"code": 404, "status": "Not Found", "message": f"未查询到学号 {student_id} 的报销记录。"}

    data = [
        {
            "apply_id": r["apply_id"],
            "student_id": r["student_id"],
            "amount": float(r["amount"]),
            "reason": r["reason"],
            "status": r["status"],
        }
        for r in rows
    ]
    return {
        "code": 200,
        "status": "Success",
        "student_id": student_id,
        "query_amount": amount,
        "total": len(data),
        "data": data,
    }


@app.post("/api/reimbursement/submit", summary="提交新的报销申请")
def submit_reimbursement(req: SubmitRequest):
    amount = parse_amount(req.amount)
    student_id = clean_student_id(req.student_id)
    if not req.reason.strip():
        raise HTTPException(status_code=400, detail="报销事由不能为空。")

    with DATA_LOCK:
        conn = get_db_connection()
        cursor = conn.cursor()
        while True:
            apply_id = f"BX{time.time_ns()}"
            cursor.execute("SELECT 1 FROM reimbursements WHERE apply_id = ?", (apply_id,))
            if cursor.fetchone() is None:
                break

        cursor.execute(
            "INSERT INTO reimbursements (apply_id, student_id, amount, reason, status) VALUES (?, ?, ?, ?, ?)",
            (apply_id, student_id, round(amount, 2), req.reason.strip(), "已提交，待初审"),
        )
        conn.commit()
        conn.close()

    return {"code": 200, "status": "Success", "message": "报销申请已提交。", "apply_id": apply_id}


@app.post("/api/reimbursement/update", summary="修改已提交报销单的金额")
def update_reimbursement(req: UpdateRequest):
    amount = parse_amount(req.new_amount)
    target_id = req.apply_id.strip()

    with DATA_LOCK:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT apply_id, student_id, amount, reason, status FROM reimbursements WHERE apply_id = ?",
            (target_id,),
        )
        row = cursor.fetchone()
        if row is None:
            conn.close()
            raise HTTPException(status_code=404, detail=f"未找到报销单 {req.apply_id}。")

        new_status = "金额已修改，重新审核"
        cursor.execute(
            "UPDATE reimbursements SET amount = ?, status = ? WHERE apply_id = ?",
            (round(amount, 2), new_status, target_id),
        )
        conn.commit()
        conn.close()

    record = {
        "报销单号": row["apply_id"],
        "学号": row["student_id"],
        "金额": f"{amount:.2f}",
        "事由": row["reason"],
        "当前状态": new_status,
    }
    return {"code": 200, "status": "Success", "message": f"报销单 {req.apply_id} 已修改。", "data": record}


@app.get("/api/reimbursement/all", summary="查看所有报销记录")
def get_all_records():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT apply_id, student_id, amount, reason, status FROM reimbursements")
    rows = cursor.fetchall()
    conn.close()

    data = [
        {
            "报销单号": r["apply_id"],
            "学号": r["student_id"],
            "金额": f"{r['amount']:.2f}",
            "事由": r["reason"],
            "当前状态": r["status"],
        }
        for r in rows
    ]
    return {"code": 200, "total": len(data), "data": data}


if __name__ == "__main__":
    # 使用 0.0.0.0 既支持本机 127.0.0.1 访问，也支持组长后续用局域网 IP (192.168.x.x) 直连！
    uvicorn.run(app, host="0.0.0.0", port=8000)