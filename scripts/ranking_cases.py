"""Challenge v1: 20 authored search tasks, four independent synthetic snapshots.

All entries are text, never imported as software. The owner of the named behavior
(or its explicitly requested direct caller/test) is relevant, not every string
match. Keep this corpus and the labels fixed across modes and later comparisons.
"""

PROJECTS = {
    "orchard-py": (
        {
            "garden/limits.py": "def watering_quota(area, rain):\n"
            "    # 按地块面积计算总量，再扣除本周降雨折算的水量\n"
            "    return max(0, 6 * area - rain)\n",
            "garden/cycle.py": "from garden.limits import watering_quota as quota\n\n"
            "def planned_cycle(area, rain, zones):\n"
            "    # 本轮供水计划：按分区向上取整\n"
            "    return (quota(area, rain) + zones - 1) // zones\n",
            "garden/soil.py": "class Probe:\n"
            "    def calibrate(self, humidity, offset):\n"
            "        return max(0, min(100, humidity + offset))\n",
            "garden/forecast.py": "forecast_cache = {}\n\n"
            "def load_forecast(region):\n    return forecast_cache.get(region)\n",
            "garden/alarms.py": "def notify(zone):\n    return f'灌溉中断：{zone}'\n",
            "garden/valves.py": "def valve_state(open_zones):\n"
            "    return '灌溉中断' if not open_zones else '运行中'\n",
            "archive/soil.py": "def calibrate(humidity, offset):\n"
            "    # 旧固件：探头数值只做偏移校正\n    return humidity + offset\n",
            "dashboard/week.py": "def week_report(amounts):\n"
            "    # 看板汇总灌溉供水量，不重新计算计划\n    return sum(amounts)\n",
            "tests/test_cycle.py": "from garden.cycle import planned_cycle\n\n"
            "def test_zones():\n    assert planned_cycle(3, 2, 3) == 6\n",
            "tests/test_limits.py": "from garden.limits import watering_quota\n\n"
            "def test_wet_week():\n    assert watering_quota(2, 20) == 0\n",
        },
        [
            (
                "地块雨后浇灌偏多，找出扣除降雨量的规则及生成本轮供水计划的调用入口。",
                ["garden/limits.py", "garden/cycle.py"],
            ),
            ("定位 Probe.calibrate 的湿度钳制逻辑，不要改旧固件换算。", ["garden/soil.py"]),
            ("灌溉中断消息通知需要带上分区编号，找负责组装通知文本的函数。", ["garden/alarms.py"]),
            ("缓存中的天气预报要能按区域失效，当前读取存储的逻辑在哪里？", ["garden/forecast.py"]),
            (
                "改动 planned_cycle 的分区取整，并联查直接覆盖这一入口的回归测试。",
                ["garden/cycle.py", "tests/test_cycle.py"],
            ),
        ],
    ),
    "parcels-py": (
        {
            "dock/weights.py": "def volume_grams(length, width, height):\n"
            "    # 体积重按外箱厘米数换算为克\n    return length * width * height // 5\n",
            "dock/chute.py": "from .weights import volume_grams\n\n"
            "def pick_chute(measured, dimensions):\n"
            "    # 分拣线在实测重量和体积重之间取较大值\n"
            "    weight = max(measured, volume_grams(*dimensions))\n"
            "    return 'heavy' if weight >= 10000 else 'standard'\n",
            "dock/stock.py": "def available_stock(on_hand, reserved):\n"
            "    return max(0, on_hand - reserved)\n",
            "dock/labels.py": "def format_label(parcel_id):\n"
            "    # 现行面单只展示编号末尾四位\n    return parcel_id[-4:]\n",
            "dock/scans.py": "from collections import deque\n"
            "outbox = deque()\n\n"
            "def buffer_scan(parcel_id):\n    outbox.append(parcel_id)\n",
            "dock/manifest.py": "from .labels import format_label\n\n"
            "def print_run(ids):\n    return [format_label(key) for key in ids]\n",
            "legacy/labels.py": "def format_label(parcel_id):\n"
            "    # 历史面单格式\n    return 'BOX-' + parcel_id\n",
            "ui/chute.py": "def pick_chute(color):\n"
            "    # 分拣线看板图例\n    return '重件' if color == 'red' else '普通件'\n",
            "tests/test_chute.py": "from dock.chute import pick_chute as choose\n\n"
            "def test_large_box():\n    assert choose(400, (50, 50, 50)) == 'heavy'\n",
            "tests/test_weights.py": "from dock.weights import volume_grams\n\n"
            "def test_volume():\n    assert volume_grams(10, 5, 2) == 20\n",
        },
        [
            (
                "体积重换算因子调整时，既要查外箱换算函数也要查重件分流时取较大值的实现。",
                ["dock/weights.py", "dock/chute.py"],
            ),
            (
                "定位 pick_chute 的实际分拣规则和大件包裹测试，不是看板图例。",
                ["dock/chute.py", "tests/test_chute.py"],
            ),
            ("包材库存被预留后，可领用数量在哪里扣减并限制非负？", ["dock/stock.py"]),
            ("现行面单的 format_label 怎样截取包裹编号末尾四位？", ["dock/labels.py"]),
            ("扫描器断网时如何暂存待上报记录？", ["dock/scans.py"]),
        ],
    ),
    "sounddesk-ts": (
        {
            "mix/limiter.ts": "// 主声道限幅器：阻止输出峰值越界\n"
            "export const boundGain = (v: number) => Math.min(1, Math.max(-1, v));\n",
            "mix/master.ts": 'import { boundGain as clamp } from "./limiter.js";\n'
            "export const masterBus = (samples: number[]) => samples.map(clamp);\n",
            "mix/fade.ts": "// 距离片尾剩余帧数决定淡出系数\n"
            "export const endFade = (left: number, length: number) => Math.min(1, left / length);\n",
            "mix/render.ts": 'import { endFade } from "./fade";\n'
            "export const renderClip = (sample: number, left: number) => sample * endFade(left, 48);\n",
            "mix/pan.ts": "export const stereoPan = (v: number, x: number) => [v * (1-x), v * x];\n",
            "mix/levels.ts": "export const gainToDb = (v: number) => 20 * Math.log10(v);\n",
            "ui/limiter.ts": "// 音量滑杆只能显示正刻度，不改变主声道音频\n"
            "export const boundGain = (v: number) => Math.max(0, v);\n",
            "ui/fade.ts": "export const caption = '片尾淡出';\n",
            "ui/catalog.ts": "export const searchTracks = (titles: string[], term: string) =>\n"
            "    titles.filter(x => x.toLowerCase().includes(term.toLowerCase()));\n",
            "tests/master.spec.ts": 'import { masterBus } from "../mix/master";\n'
            "export const samplePeak = () => masterBus([1.4, -1.2]);\n",
        },
        [
            (
                "主声道要保留负半波，找出 boundGain 的音频限幅实现与调用它的总线。",
                ["mix/limiter.ts", "mix/master.ts"],
            ),
            (
                "片尾淡出不够平滑，检查剩余帧换算系数和应用到采样值的渲染函数。",
                ["mix/fade.ts", "mix/render.ts"],
            ),
            ("左右声道平移时，如何把单路信号按比例分到两边？", ["mix/pan.ts"]),
            ("无声输入时 gainToDb 会返回负无穷，找到这个对数换算函数。", ["mix/levels.ts"]),
            ("音轨搜索需要忽略大小写，当前标题筛选实现在哪？", ["ui/catalog.ts"]),
        ],
    ),
    "canvas-ts": (
        {
            "src/geometry/point.ts": "export type Point = { x: number; y: number };\n",
            "src/geometry/snap.ts": 'import type { Point } from "./point";\n'
            "// 拖拽结束后按网格间隔吸附\n"
            "export function snapToGrid(p: Point, step: number): Point {\n"
            "    const round = (n: number) => Math.round(n / step) * step;\n"
            "    return { x: round(p.x), y: round(p.y) };\n}\n",
            "src/geometry/index.ts": 'export { snapToGrid as align } from "./snap";\n',
            "src/drag.ts": 'import { align } from "./geometry";\n'
            "export const drop = (x: number, y: number) => align({x, y}, 8);\n",
            "src/history.ts": "export const undo = (stack: string[]) => stack.pop();\n",
            "src/export.ts": "export const exportSvg = (body: string) => '<svg>' + body + '</svg>';\n",
            "src/view.ts": "export const screenToWorld = (x: number, zoom: number) => x / zoom;\n",
            "ui/toolbar.ts": "export const snapToGrid = '网格吸附';\n",
            "ui/menu.ts": "export const actions = ['导出矢量图', '撤销', '拖拽'];\n",
            "tests/drag.test.ts": 'import { drop } from "../src/drag";\n'
            "export const aligned = () => drop(1, 9).y === 8;\n",
        },
        [
            (
                "网格吸附算法需要增加第三个坐标，请同时定位 snapToGrid 函数和它引用的点类型。",
                ["src/geometry/snap.ts", "src/geometry/point.ts"],
            ),
            (
                "拖拽完成后默认间隔从八改为四，找 drop 的入口及验证对齐结果的测试。",
                ["src/drag.ts", "tests/drag.test.ts"],
            ),
            ("定位把吸附函数以 align 名字重新导出的几何模块入口。", ["src/geometry/index.ts"]),
            ("导出矢量图时，哪里在拼装 SVG 外层元素，而非菜单文案？", ["src/export.ts"]),
            ("画布缩放以后，如何将屏幕横坐标转成世界坐标？", ["src/view.ts"]),
        ],
    ),
}
