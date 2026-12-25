"""Synthetic repository snapshots and reference edits for the AgentBench protocol.

These are inert strings, including the tests. Hidden tests are deliberately separate
from the snapshot so indexing, model prompts and edit tools cannot see their source.
"""

from dataclasses import dataclass
from textwrap import dedent


@dataclass(frozen=True)
class Case:
    slug: str
    title: str
    prompt: str
    files: dict[str, str]
    target: str
    before: str
    after: str
    near_miss: str
    hidden: str


def _source(text: str) -> str:
    return dedent(text).strip() + "\n"


def _case(
    *,
    slug: str,
    title: str,
    prompt: str,
    target: str,
    purpose: str,
    before: str,
    after: str,
    mutation: tuple[str, str],
    caller: tuple[str, str],
    distractor: tuple[str, str],
    visible: str,
    hidden: str,
) -> Case:
    baseline, reference = _source(before), _source(after)
    anchor, error = mutation
    if reference.count(anchor) != 1:
        raise ValueError(f"{slug}: mutation must identify one reference rule")
    files = {
        target: f'"""{purpose}"""\n\n{baseline}',
        caller[0]: _source(caller[1]),
        distractor[0]: _source(distractor[1]),
        f"tests/test_{target}": _source(visible),
    }
    return Case(
        slug,
        title,
        prompt,
        files,
        target,
        baseline,
        reference,
        reference.replace(anchor, error, 1),
        _source(hidden),
    )


CASES: tuple[Case, ...] = (
    _case(
        slug="sensor",
        title="连续超限告警",
        prompt=(
            "园区环境看板现在遇到一次尖峰就报警。请改为连续达到指定次数才触发："
            "读数必须严格高于上限，等于上限、正常读数和缺失值 None 都中断连续计数。"
            "返回第一次达到次数的那条采样的零基下标，未触发返回 None。"
            "要求的连续次数是整数，小于 1 时仍抛出 ValueError。"
        ),
        target="sensor_alarm.py",
        purpose="环境看板：根据连续采样读数和上限判断告警首次触发的下标。",
        before="""
            def first_alarm(readings, limit, required):
                if required < 1:
                    raise ValueError("invalid streak")
                for index, value in enumerate(readings):
                    if value is not None and value > limit:
                        return index
                return None
        """,
        after="""
            def first_alarm(readings, limit, required):
                if required < 1:
                    raise ValueError("invalid streak")
                streak = 0
                for index, value in enumerate(readings):
                    if value is not None and value > limit:
                        streak += 1
                        if streak == required:
                            return index
                    else:
                        streak = 0
                return None
        """,
        mutation=("value > limit", "value >= limit"),
        caller=(
            "status_board.py",
            """
            from sensor_alarm import first_alarm


            def alarm_badge(readings, upper, required):
                index = first_alarm(readings, upper, required)
                return "clear" if index is None else f"sample-{index + 1}"
        """,
        ),
        distractor=(
            "sensor_stats.py",
            """
            def peak(readings):
                return max((v for v in readings if v is not None), default=None)
        """,
        ),
        visible="""
            import unittest
            from sensor_alarm import first_alarm
            from status_board import alarm_badge


            class TestAlarmBoard(unittest.TestCase):
                def test_one_hit(self):
                    self.assertEqual(first_alarm([1, 7], 5, 1), 1)

                def test_clear_badge(self):
                    self.assertEqual(alarm_badge([None, 2], 5, 2), "clear")

                def test_invalid_streak(self):
                    with self.assertRaises(ValueError):
                        first_alarm([], 5, 0)
        """,
        hidden="""
            import unittest
            from sensor_alarm import first_alarm


            class TestAlarmEdges(unittest.TestCase):
                def test_first_complete_streak(self):
                    self.assertEqual(first_alarm([1, 9, 10, 12], 8, 2), 2)

                def test_missing_breaks_streak(self):
                    self.assertIsNone(first_alarm([10, None, 11], 8, 2))

                def test_equal_is_not_above(self):
                    self.assertIsNone(first_alarm([9, 8, 9], 8, 2))

                def test_restart_after_normal(self):
                    self.assertEqual(first_alarm([6, 1, 7, 9], 5, 2), 3)
        """,
    ),
    _case(
        slug="feed",
        title="动态流游标分页",
        prompt=(
            "修复动态流分页在同一秒发布多条内容时漏项的问题。每条记录为唯一的"
            "（整数时间戳，字符串编号）二元组，按时间戳、编号依次降序排列，不得改动输入列表。"
            "若提供游标，只取严格排在游标之后的记录。返回本页列表及下一游标："
            "仅当仍有下一页时才用本页末条作游标，否则返回 None。页容量非正时抛出 ValueError。"
        ),
        target="post_feed.py",
        purpose="动态流分页：按时间戳和编号排列发布记录，返回本页列表与下一游标。",
        before="""
            def read_page(rows, limit, cursor=None):
                if limit <= 0:
                    raise ValueError("invalid page size")
                ordered = sorted(rows, key=lambda item: item[0], reverse=True)
                if cursor is not None:
                    ordered = [item for item in ordered if item[0] < cursor[0]]
                page = ordered[:limit]
                return page, page[-1] if len(page) == limit else None
        """,
        after="""
            def read_page(rows, limit, cursor=None):
                if limit <= 0:
                    raise ValueError("invalid page size")
                ordered = sorted(rows, reverse=True)
                if cursor is not None:
                    ordered = [item for item in ordered if item < cursor]
                page = ordered[:limit]
                return page, page[-1] if len(ordered) > limit else None
        """,
        mutation=("len(ordered) > limit", "len(ordered) >= limit"),
        caller=(
            "news_panel.py",
            """
            from post_feed import read_page


            def newest_ids(rows, count):
                page, _ = read_page(rows, count)
                return [key for _, key in page]
        """,
        ),
        distractor=(
            "post_summary.py",
            """
            def headline(body):
                return body.strip().split("\\n", 1)[0]
        """,
        ),
        visible="""
            import unittest
            from post_feed import read_page
            from news_panel import newest_ids


            class TestNewsPanel(unittest.TestCase):
                def test_empty(self):
                    self.assertEqual(read_page([], 3), ([], None))

                def test_newest(self):
                    self.assertEqual(newest_ids([(3, "a"), (7, "b")], 1), ["b"])

                def test_nonpositive_limit(self):
                    with self.assertRaises(ValueError):
                        read_page([], 0)
        """,
        hidden="""
            import unittest
            from post_feed import read_page


            class TestFeedEdges(unittest.TestCase):
                def test_tie_break(self):
                    rows = [(6, "a"), (6, "c"), (6, "b")]
                    page, cursor = read_page(rows, 2)
                    self.assertEqual(page, [(6, "c"), (6, "b")])
                    self.assertEqual(cursor, (6, "b"))

                def test_same_time_after_cursor(self):
                    rows = [(6, "b"), (5, "z"), (6, "c"), (6, "a")]
                    self.assertEqual(read_page(rows, 3, (6, "b")), ([(6, "a"), (5, "z")], None))

                def test_exact_final_page_has_no_cursor(self):
                    rows = [(8, "x"), (7, "y")]
                    self.assertEqual(read_page(rows, 2), (rows, None))

                def test_input_unchanged(self):
                    rows = [(1, "x"), (2, "z")]
                    read_page(rows, 1)
                    self.assertEqual(rows, [(1, "x"), (2, "z")])
        """,
    ),
    _case(
        slug="tags",
        title="多语言馆藏标签",
        prompt=(
            "馆藏目录导入多语言标签时出现重复。每个标签先去掉首尾空白，忽略空串，"
            "再做 Unicode NFC 规范化。按规范化文本的 casefold() 结果去重，"
            "保留首次出现的规范化显示文本及顺序。不要使用兼容规范化，"
            "全角和半角标签应能分别保留。返回新的字符串列表。"
        ),
        target="catalog_tags.py",
        purpose="整理多语言馆藏标签，按首次出现顺序生成显示列表。",
        before="""
            def clean_tags(labels):
                return list(dict.fromkeys(labels))
        """,
        after="""
            from unicodedata import normalize


            def clean_tags(labels):
                result = []
                seen = set()
                for label in labels:
                    display = normalize("NFC", label.strip())
                    fingerprint = display.casefold()
                    if display and fingerprint not in seen:
                        seen.add(fingerprint)
                        result.append(display)
                return result
        """,
        mutation=("display.casefold()", "display.lower()"),
        caller=(
            "label_card.py",
            """
            from catalog_tags import clean_tags


            def card_text(tags):
                return " / ".join(clean_tags(tags))
        """,
        ),
        distractor=(
            "catalog_id.py",
            """
            def item_reference(shelf, position):
                return f"{shelf}-{position:04}"
        """,
        ),
        visible="""
            import unittest
            from catalog_tags import clean_tags
            from label_card import card_text


            class TestLabelCard(unittest.TestCase):
                def test_no_tags(self):
                    self.assertEqual(clean_tags([]), [])

                def test_deduplicate(self):
                    self.assertEqual(clean_tags(["图册", "图册"]), ["图册"])

                def test_order(self):
                    self.assertEqual(card_text(["Wood", "Ink", "Wood"]), "Wood / Ink")
        """,
        hidden=r"""
            import unittest
            from catalog_tags import clean_tags


            class TestCatalogEdges(unittest.TestCase):
                def test_strip_and_drop_blanks(self):
                    self.assertEqual(clean_tags(["  ", " 雪 ", "", "雪"]), ["雪"])

                def test_first_display_is_nfc(self):
                    self.assertEqual(clean_tags(["Cafe\u0301", "Café"]), ["Café"])

                def test_unicode_casefold(self):
                    self.assertEqual(clean_tags(["Straße", "STRASSE"]), ["Straße"])

                def test_no_width_folding(self):
                    self.assertEqual(clean_tags(["A", "Ａ", "a"]), ["A", "Ａ"])
        """,
    ),
    _case(
        slug="clips",
        title="视频剪辑区间合并",
        prompt=(
            "剪辑台需要合并乱序的视频片段。每段是起止帧组成的左闭右开整数区间，"
            "先按起始帧排序，只合并真正重叠的片段；首尾相接要保留剪切点。"
            "嵌套片段不能缩短外层范围。返回按时间排列的二元组列表，不要修改输入。"
            "起始帧为负或终止帧不大于起始帧时抛出 ValueError。"
        ),
        target="cut_ranges.py",
        purpose="视频剪辑台：根据起止帧合并重叠片段，保留独立剪切点。",
        before="""
            def merge_clips(clips):
                merged = []
                for start, stop in clips:
                    if start < 0 or stop <= start:
                        raise ValueError("invalid clip")
                    if merged and start <= merged[-1][1]:
                        left, right = merged[-1]
                        merged[-1] = (left, max(right, stop))
                    else:
                        merged.append((start, stop))
                return merged
        """,
        after="""
            def merge_clips(clips):
                merged = []
                for start, stop in sorted(clips):
                    if start < 0 or stop <= start:
                        raise ValueError("invalid clip")
                    if merged and start < merged[-1][1]:
                        left, right = merged[-1]
                        merged[-1] = (left, max(right, stop))
                    else:
                        merged.append((start, stop))
                return merged
        """,
        mutation=("max(right, stop)", "stop"),
        caller=(
            "timeline_panel.py",
            """
            from cut_ranges import merge_clips


            def selected_frames(clips):
                return sum(stop - start for start, stop in merge_clips(clips))
        """,
        ),
        distractor=(
            "frame_clock.py",
            """
            def frame_seconds(frame, fps):
                return frame / fps
        """,
        ),
        visible="""
            import unittest
            from cut_ranges import merge_clips
            from timeline_panel import selected_frames


            class TestTimelinePanel(unittest.TestCase):
                def test_empty(self):
                    self.assertEqual(merge_clips([]), [])

                def test_disjoint(self):
                    self.assertEqual(merge_clips([(0, 2), (4, 6)]), [(0, 2), (4, 6)])

                def test_overlap(self):
                    self.assertEqual(selected_frames([(2, 6), (3, 7)]), 5)
        """,
        hidden="""
            import unittest
            from cut_ranges import merge_clips


            class TestClipEdges(unittest.TestCase):
                def test_unsorted_copy(self):
                    clips = [(7, 9), (0, 2)]
                    self.assertEqual(merge_clips(clips), [(0, 2), (7, 9)])
                    self.assertEqual(clips, [(7, 9), (0, 2)])

                def test_adjacent_is_a_cut(self):
                    self.assertEqual(merge_clips([(2, 5), (5, 9)]), [(2, 5), (5, 9)])

                def test_nested_keeps_outer_end(self):
                    self.assertEqual(merge_clips([(1, 12), (4, 7), (10, 14)]), [(1, 14)])

                def test_bad_interval(self):
                    with self.assertRaises(ValueError):
                        merge_clips([(0, 4), (2, 2)])
                    with self.assertRaises(ValueError):
                        merge_clips([(-1, 3)])
        """,
    ),
    _case(
        slug="aisle",
        title="仓内机器人最短路径",
        prompt=(
            "仓内机器人现在用直线估距，遇到货架会低估步数。请在非空的等宽字符串网格中"
            "求从起点到终点的最少步数，坐标为合法的零基（行，列）二元组。"
            "只能上下左右走，每步一格；点号可通行，井号表示货架。无法到达或任一端点"
            "为货架都返回 None，只有同一个可通行位置才返回 0。不要改变地图。"
        ),
        target="aisle_path.py",
        purpose="仓内机器人根据网格中的货架和起点、终点坐标计算最少步数。",
        before="""
            def walking_steps(grid, start, goal):
                sr, sc = start
                gr, gc = goal
                return abs(sr - gr) + abs(sc - gc)
        """,
        after="""
            from collections import deque


            def walking_steps(grid, start, goal):
                sr, sc = start
                gr, gc = goal
                if grid[sr][sc] == "#" or grid[gr][gc] == "#":
                    return None
                queue = deque([(start, 0)])
                seen = {start}
                while queue:
                    (row, col), distance = queue.popleft()
                    if (row, col) == goal:
                        return distance
                    for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                        r, c = row + dr, col + dc
                        if not (0 <= r < len(grid) and 0 <= c < len(grid[0])):
                            continue
                        if grid[r][c] == "." and (r, c) not in seen:
                            seen.add((r, c))
                            queue.append(((r, c), distance + 1))
                return None
        """,
        mutation=(
            'if grid[sr][sc] == "#" or grid[gr][gc] == "#":',
            'if start != goal and (grid[sr][sc] == "#" or grid[gr][gc] == "#"):',
        ),
        caller=(
            "route_card.py",
            """
            from aisle_path import walking_steps


            def travel_time(grid, start, goal, seconds_per_step):
                steps = walking_steps(grid, start, goal)
                return None if steps is None else steps * seconds_per_step
        """,
        ),
        distractor=(
            "rack_codes.py",
            """
            def rack_code(row, col):
                return f"R{row:02}C{col:02}"
        """,
        ),
        visible="""
            import unittest
            from aisle_path import walking_steps
            from route_card import travel_time


            class TestRouteCard(unittest.TestCase):
                def test_open_aisle(self):
                    self.assertEqual(walking_steps(["...", "..."], (0, 0), (1, 2)), 3)

                def test_stationary(self):
                    self.assertEqual(walking_steps(["."], (0, 0), (0, 0)), 0)

                def test_route_time(self):
                    self.assertEqual(travel_time(["..."], (0, 0), (0, 2), 4), 8)
        """,
        hidden="""
            import unittest
            from aisle_path import walking_steps


            class TestAisleEdges(unittest.TestCase):
                def test_detour(self):
                    grid = ["...", ".#.", "..."]
                    self.assertEqual(walking_steps(grid, (1, 0), (1, 2)), 4)
                    self.assertEqual(grid, ["...", ".#.", "..."])

                def test_separated(self):
                    self.assertIsNone(walking_steps([".#.", ".#.", ".#."], (0, 0), (0, 2)))

                def test_blocked_stationary(self):
                    self.assertIsNone(walking_steps(["#."], (0, 0), (0, 0)))

                def test_blocked_endpoint(self):
                    self.assertIsNone(walking_steps([".#"], (0, 0), (0, 1)))
        """,
    ),
)
