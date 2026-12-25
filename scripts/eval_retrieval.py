"""Offline retrieval regression suite. Synthetic files, not model-quality or runtime tests."""

from __future__ import annotations

import argparse
import io
import json
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))
from repomind.indexer import build_index, ingest, search

# Each target owns the behavior named in the query, not merely a matching word.
# Keep labels and distractors fixed when comparing different retrieval strategies.
PROJECTS = {
    "library-py": (
        {
            "desk/loans.py": "from desk.calendar import due\n"
            "def renew(loan):\n    # 每笔借阅最多续借两次\n"
            "    if loan.extensions >= 2: raise ValueError('limit')\n    return due(loan.date)",
            "desk/calendar.py": "from datetime import timedelta\n"
            "def due(start):\n    # 借阅期限按自然日计算\n    return start + timedelta(days=30)",
            "desk/fines.py": "def penalty(days):\n    # 逾期每天五角，封顶 20 元，金额用分\n"
            "    return min(2000, max(0, days) * 50)",
            "desk/holds.py": "from desk.fines import penalty\n"
            "def reserve(reader):\n    # 有未付罚款的读者不允许预约\n"
            "    return penalty(reader.late_days) == 0",
            "desk/shelf.py": "def locate(book):\n    return f'{book.floor}-{book.zone}'",
            "desk/digest.py": "def digest(reader):\n    # 每周借阅摘要\n    return len(reader.loans)",
            "desk/find.py": "def find_title(books, prefix):\n"
            "    return [book for book in books if book.title.startswith(prefix)]",
            "desk/barcode.py": "def barcode(book):\n    return str(book.isbn).zfill(13)",
            "tests/test_fines.py": "from desk.fines import penalty\n"
            "def test_zero_days(): assert penalty(0) == 0",
        },
        [
            ("为什么第三次续借会被拒绝？找到限制次数的实现", ["desk/loans.py"]),
            (
                "将逾期罚款上限调整为三十元，并检查预约资格的判断",
                ["desk/fines.py", "desk/holds.py"],
            ),
            ("把借阅期限从自然日改为工作日", ["desk/calendar.py"]),
            ("根据书架所在区域和楼层拼接馆藏位置的逻辑在哪里？", ["desk/shelf.py"]),
        ],
    ),
    "studio-ts": (
        {
            "ui/upload.ts": 'import { allowed } from "./mime";\n'
            "export const upload = (file: File) => allowed(file.type) && file.size < 5242880;",
            "ui/mime.ts": "// 上传白名单只接受 PNG 文件\n"
            "export const allowed = (type: string) => type === 'image/png';",
            "ui/share.ts": "export const canShare = (role: string) => role === 'owner';",
            "ui/palette.ts": "// 主题切换时的按钮背景色\n"
            "export const accent = (dark: boolean) => dark ? '#ddd' : '#111';",
            "ui/preview.ts": 'import { accent } from "./palette";\n'
            "export const preview = (dark: boolean) => ({border: accent(dark)});",
            "ui/history.ts": "export const undo = (history: string[]) => history.pop();",
            "ui/api.ts": "export const query = async (url: string) => fetch(url);",
            "ui/export.ts": 'import { canShare } from "./share";\n'
            "export const download = (role: string) => canShare(role) ? 'file' : null;",
            "ui/session.ts": "export const isOwner = (id: string, user: string) => user === id;",
        },
        [
            ("允许上传 JPEG，检查类型白名单和文件大小入口", ["ui/mime.ts", "ui/upload.ts"]),
            (
                "导出时应按角色限制权限，请定位下载入口和共享权限规则",
                ["ui/export.ts", "ui/share.ts"],
            ),
            ("深色主题里的按钮背景色应该在哪里修改？", ["ui/palette.ts"]),
            ("撤销上一次编辑时需要从历史栈弹出最后一项", ["ui/history.ts"]),
        ],
    ),
    "mailer-py": (
        {
            "jobs/retry.py": "def backoff(attempt):\n    return min(60, 2 ** attempt)",
            "jobs/delivery.py": "from jobs.retry import backoff\n"
            "def deliver(email, attempt):\n    return email.send(delay=backoff(attempt))",
            "jobs/quiet.py": "def silenced(hour):\n    # 夜间免打扰，跨越零点\n    return hour < 8 or hour >= 22",
            "jobs/dupes.py": "def accepted(key, seen):\n    # 消息去重，忽略重复的事件编号\n"
            "    if key in seen: return False\n    seen.add(key)\n    return True",
            "jobs/summary.py": "def render(total, errors):\n    return {'success': total-errors}",
            "jobs/sms.py": "from jobs.quiet import silenced\n"
            "def notify(hour):\n    # 短信通知需要遵守静默时段\n    return not silenced(hour)",
            "jobs/validate.py": "def valid(email):\n    return '@' in email",
            "jobs/archive.py": "def archive(event):\n    return event.to_json()",
            "tests/test_quiet.py": "from jobs.quiet import silenced\n"
            "def test_midnight(): assert silenced(0)",
        },
        [
            ("夜间免打扰时间延长到早上九点，检查短信通知入口", ["jobs/quiet.py", "jobs/sms.py"]),
            (
                "邮件投递失败后要做重试，定位等待时长和发送调用",
                ["jobs/retry.py", "jobs/delivery.py"],
            ),
            ("消息去重在哪判断事件编号是否已经处理？", ["jobs/dupes.py"]),
            ("邮箱格式校验必须确认域名部分不为空", ["jobs/validate.py"]),
        ],
    ),
    "transit-ts": (
        {
            "src/pass.ts": "export const passValid = (now: number, expires: number) => now < expires;",
            "src/fare.ts": "// 起步价覆盖前十公里，之后每公里加收五角\n"
            "export const fare = (km: number) => 200 + Math.max(0, km - 10) * 50;",
            "src/trip.ts": 'import { fare } from "./fare";\n'
            "export const tripTotal = (km: number, count: number) => fare(km) * count;",
            "src/eta.ts": "// 预计到站时间向上取整到分钟\n"
            "export const eta = (seconds: number) => Math.ceil(seconds / 60);",
            "src/route.ts": "export const route = (stops: string[]) => stops.join(' → ');",
            "src/cache.ts": "export const cache = new Map<string, number>();",
            "src/live.ts": 'import { cache } from "./cache";\n'
            "export const update = (bus: string, position: number) => cache.set(bus, position);",
            "src/balance.ts": "export const balance = (amount: number) => amount / 100;",
            "src/labels.ts": "export const title = '预计到站';",
        },
        [
            ("起步价内的里程从十公里改成八公里", ["src/fare.ts"]),
            ("车辆位置更新时应写入缓存，查找写入方和存储对象", ["src/live.ts", "src/cache.ts"]),
            ("预计到站时间换算成分钟时是否做了向上取整？", ["src/eta.ts"]),
            ("月票过期后仍能进站，检查有效期的比较逻辑", ["src/pass.ts"]),
        ],
    ),
}


def snapshot(files: dict[str, str]) -> dict[str, str]:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path, text in files.items():
            archive.writestr("fixture/" + path, text)
    result = ingest(buffer.getvalue())
    if result != files:
        raise RuntimeError("Unexpected dropped or normalized benchmark source")
    return result


def evaluate() -> dict:
    rows = []
    for name, (source, questions) in PROJECTS.items():
        files = snapshot(source)
        index = build_index(files)
        for query, targets in questions:
            gold = set(targets)
            if not gold or not gold <= files.keys():
                raise RuntimeError(f"Bad target in {name}: {targets}")
            refs = search(files, index, query, limit=20)
            for ref in refs:
                lines = files[ref["path"]].splitlines()
                start, end = ref["start"], ref["end"]
                if not (1 <= start <= end <= len(lines)) or ref["snippet"] != "\n".join(
                    lines[start - 1 : end]
                ):
                    raise RuntimeError(f"Bad citation in {name}: {ref}")
            paths = list(dict.fromkeys(ref["path"] for ref in refs))[:8]
            rank = next((i for i, p in enumerate(paths, 1) if p in gold), None)
            rows.append(
                {
                    "project": name,
                    "query": query,
                    "targets": targets,
                    "retrieved": paths,
                    "hit@1": int(rank == 1),
                    "recall@3": len(gold.intersection(paths[:3])) / len(gold),
                    "rr@8": 1 / rank if rank else 0,
                }
            )
    return {
        "queries": len(rows),
        "projects": len(PROJECTS),
        "hit@1": sum(r["hit@1"] for r in rows) / len(rows),
        "recall@3": sum(r["recall@3"] for r in rows) / len(rows),
        "mrr@8": sum(r["rr@8"] for r in rows) / len(rows),
        "cases": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Include per-question predictions")
    result = evaluate()
    if not parser.parse_args().json:
        result.pop("cases")
    print(json.dumps(result, ensure_ascii=False, indent=2))
