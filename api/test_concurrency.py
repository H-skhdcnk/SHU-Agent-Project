import json
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

BASE_URL = "http://127.0.0.1:8000/api/reimbursement"


def send_post(endpoint: str, payload: dict):
    url = f"{BASE_URL}/{endpoint}"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    start_t = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            cost_ms = (time.perf_counter() - start_t) * 1000
            return resp.status, body, cost_ms
    except urllib.error.HTTPError as e:
        body = json.loads(e.read().decode("utf-8"))
        cost_ms = (time.perf_counter() - start_t) * 1000
        return e.code, body, cost_ms
    except Exception as e:
        cost_ms = (time.perf_counter() - start_t) * 1000
        return 500, {"error": str(e)}, cost_ms


def worker_task(task_id: int):
    """模拟 3 类混合并发请求：正常查询、并发写入提交、异常参数干扰"""
    if task_id % 3 == 0:
        # 1. 正常高并发查询（带中文单位，顺便测正则清洗）
        code, res, ms = send_post("status", {"student_id": "202400101", "amount": "150元"})
        ok = (code == 200 and res.get("status") == "Success")
        err_msg = res.get("message") or res.get("detail") or res.get("error") or f"HTTP {code}"
        info = f"查询成功(共{res.get('total', 0)}条记录)" if ok else f"查询失败({err_msg})"
        return f"任务#{task_id:02d} [并发查询]", ok, ms, info

    elif task_id % 3 == 1:
        # 2. 并发写入新报销单（考验 SQLite 写锁与抗冲突能力）
        code, res, ms = send_post(
            "submit",
            {"student_id": f"202499{task_id:03d}", "amount": "88.5", "reason": f"并发压测报销单_{task_id}"},
        )
        ok = (code == 200 and res.get("status") == "Success")
        err_msg = res.get("message") or res.get("detail") or res.get("error") or f"HTTP {code}"
        info = f"写入成功(单号:{res.get('apply_id')})" if ok else f"写入失败({err_msg})"
        return f"任务#{task_id:02d} [并发写入]", ok, ms, info

    else:
        # 3. 异常参数干扰测试（故意传负数金额，验证防御机制是否正常拦截返回 400）
        code, res, ms = send_post("status", {"student_id": "202400101", "amount": "-50"})
        ok = (code == 400)
        err_msg = res.get("detail") or res.get("message") or ""
        info = f"成功拦截(HTTP {code}: {err_msg})" if ok else f"未拦截(HTTP {code})"
        return f"任务#{task_id:02d} [异常防御]", ok, ms, info


if __name__ == "__main__":
    TOTAL_REQUESTS = 24  # 模拟 24 个并发请求同时涌入
    print(f"开始并发抗干扰压测（共 {TOTAL_REQUESTS} 个混合请求，10 线程并发）...\n")

    start_all = time.perf_counter()
    results = []
    with ThreadPoolExecutor(max_workers=10) as executor:
        futures = [executor.submit(worker_task, i) for i in range(TOTAL_REQUESTS)]
        for future in as_completed(futures):
            results.append(future.result())

    total_time = (time.perf_counter() - start_all) * 1000
    results.sort(key=lambda x: x[0])

    success_count = sum(1 for r in results if r[1])
    avg_ms = sum(r[2] for r in results) / len(results)

    for label, ok, ms, info in results:
        icon = "✅" if ok else "❌"
        print(f"{icon} {label} | 耗时: {ms:6.1f} ms | 结果: {info}")

    print("\n" + "=" * 65)
    print(f"总结：总请求 {TOTAL_REQUESTS} 条 | 通过 {success_count} 条 | 通过率 {success_count / TOTAL_REQUESTS * 100:.1f}%")
    print(f"总耗时：{total_time:.1f} ms | 单请求平均响应：{avg_ms:.1f} ms")
    print("=" * 65)