#!/usr/bin/env python3
"""
配图生成脚本（APImart / gemini-3-pro-image-preview，即 Nano Banana 2）

被 server.py 编排调用：
    python3 generate_images.py <prompts.json> <out_dir>

prompts.json 格式： {"prompts": ["<英文场景> <风格后缀>", ...]}  （通常 3 条）
输出： 在 out_dir 下写 image_1_开头.jpg / image_2_中段.jpg / image_3_结尾.jpg
       以及 results.json（prompt → 文件名 映射）

与 article-illustrator skill 用同一个 APImart 模型与异步流程；
仅用标准库（urllib），不引入额外依赖。API key 从 .env / 环境变量读取，
绝不写进代码或日志。
"""

import sys, os, json, time, urllib.request, urllib.error
from pathlib import Path

SUBMIT_URL = "https://api.apimart.ai/v1/images/generations"
TASK_URL = "https://api.apimart.ai/v1/tasks/{}?language=zh"
MODEL = "gemini-3-pro-image-preview"
SIZE = "16:9"
RESOLUTION = "2K"
POLL_INTERVAL = 3
POLL_TIMEOUT = 180
LABELS = ["开头", "中段", "结尾"]

# 直连，不走代理（与已验证的调用方式一致）
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def read_api_key():
    if os.environ.get("APIMART_API_KEY"):
        return os.environ["APIMART_API_KEY"].strip()
    here = Path(__file__).resolve().parent
    for env_path in [here / ".env", here.parent / ".env"]:
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() == "APIMART_API_KEY":
                    return v.strip().strip('"').strip("'")
    return None


def _request(method, url, api_key, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"Bearer {api_key}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with _opener.open(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def submit(prompt, api_key):
    body = {"model": MODEL, "prompt": prompt, "size": SIZE, "n": 1, "resolution": RESOLUTION}
    res = _request("POST", SUBMIT_URL, api_key, body)
    if res.get("code") and res["code"] != 200:
        raise RuntimeError(f"提交被拒: {res}")
    task_id = (res.get("data") or [{}])[0].get("task_id")
    if not task_id:
        raise RuntimeError(f"未拿到 task_id: {res}")
    return task_id


def poll(task_id, api_key):
    deadline = time.time() + POLL_TIMEOUT
    while time.time() < deadline:
        res = _request("GET", TASK_URL.format(task_id), api_key)
        data = res.get("data") or {}
        status = data.get("status")
        if status == "completed":
            url = (((data.get("result") or {}).get("images") or [{}])[0].get("url") or [None])[0]
            if not url:
                raise RuntimeError(f"完成但无图片 URL: {data}")
            return url
        if status in ("failed", "cancelled"):
            raise RuntimeError(f"任务{status}: {data}")
        time.sleep(POLL_INTERVAL)
    raise RuntimeError(f"轮询超时 task_id={task_id}")


def download(url, dest):
    with _opener.open(url, timeout=120) as resp:
        dest.write_bytes(resp.read())


def main():
    if len(sys.argv) < 3:
        log("用法: generate_images.py <prompts.json> <out_dir>")
        sys.exit(2)

    prompts_path, out_dir = Path(sys.argv[1]), Path(sys.argv[2])
    out_dir.mkdir(parents=True, exist_ok=True)

    api_key = read_api_key()
    if not api_key:
        log("✖ 未找到 APIMART_API_KEY（检查 .env 或环境变量）")
        sys.exit(1)

    prompts = json.loads(prompts_path.read_text(encoding="utf-8")).get("prompts", [])
    if not prompts:
        log("✖ prompts 为空")
        sys.exit(1)

    results, ok = [], 0
    for i, prompt in enumerate(prompts, 1):
        label = LABELS[i - 1] if i - 1 < len(LABELS) else f"图{i}"
        filename = f"image_{i}_{label}.jpg"
        dest = out_dir / filename
        try:
            log(f"→ [{label}] 提交中…")
            task_id = submit(prompt, api_key)
            log(f"→ [{label}] task_id={task_id}，轮询中…")
            url = poll(task_id, api_key)
            download(url, dest)
            log(f"✓ [{label}] 已保存 {filename}")
            results.append({"index": i, "label": label, "filename": filename,
                            "prompt": prompt, "source_url": url})
            ok += 1
        except (urllib.error.URLError, RuntimeError, ValueError) as e:
            log(f"✖ [{label}] {e}")
            results.append({"index": i, "label": label, "error": str(e)})

    (out_dir / "results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    if ok == 0:
        log("✖ 全部失败")
        sys.exit(1)
    log(f"✓ 完成 {ok}/{len(prompts)} 张")
    sys.exit(0)


if __name__ == "__main__":
    main()
