"""Synthetic identifier retrieval fixtures, frozen before evaluating any rankings.

Each project maps to (source files, questions). A question names the full set of
relevant files, not a preferred ordering. Empty labels are absent-identifier controls.
The two splits have distinct domains, paths, business vocabulary and implementation.
"""

DEV = {
    "pressroom-py": (
        {
            "press/sheets.py": (
                "def duplex_sheet_count(pages, copies):\n"
                "    # 每份从正面开始，奇数页的背面留白。\n"
                "    return ((pages + 1) // 2) * copies\n"
            ),
            "press/queue.py": (
                "def pending_count(jobs):\n"
                "    return sum(job.stage == 'waiting' for job in jobs)\n\n"
                "def select_print_job(jobs):\n"
                "    waiting = (job for job in jobs if job.stage == 'waiting')\n"
                "    return min(waiting, key=lambda job: (-job.priority, job.arrived_at), default=None)\n"
            ),
            "press/alerts.py": (
                "def pending_count(alerts):\n"
                "    # 操作台只统计尚未确认的设备告警。\n"
                "    return sum(not event.acknowledged for event in alerts)\n"
            ),
            "press/toner.py": (
                "def toner_reserve_pct(capacity, consumed):\n"
                "    return max(0, (capacity - consumed) * 100 // capacity)\n"
            ),
            "press/preflight.py": (
                "from press.sheets import duplex_sheet_count\n\n"
                "def fits_paper_tray(ticket, available):\n"
                "    needed = duplex_sheet_count(ticket.pages, ticket.copies)\n"
                "    return needed <= available\n"
            ),
            "press/dispatch.py": (
                "from press.queue import select_print_job\n"
                "from press.preflight import fits_paper_tray\n\n"
                "def release_next(jobs, printer):\n"
                "    ticket = select_print_job(jobs)\n"
                "    if ticket and fits_paper_tray(ticket, printer.sheets):\n"
                "        printer.send(ticket)\n"
            ),
            "press/marks.py": (
                "def job_qr_payload(batch_id, serial):\n"
                "    return f'PRESS:{batch_id}:{serial:06d}'\n"
            ),
            "press/binding.py": (
                "def spine_width_mm(sheet_count, microns):\n"
                "    return sheet_count * microns / 1000\n"
            ),
            "press/tray_sensor.py": (
                "def paper_tray_warning(sensor):\n"
                "    return sensor.jammed or sensor.remaining < 10\n"
            ),
            "tests/test_sheets.py": (
                "from press.sheets import duplex_sheet_count\n\n"
                "def test_odd_pages_are_not_shared_between_copies():\n"
                "    assert duplex_sheet_count(3, 2) == 4\n"
            ),
        },
        [
            ("duplexsheetcount implementation", ["press/sheets.py"]),
            ("tonerReservePct 是怎么换算百分比的？", ["press/toner.py"]),
            ("jobQRPayload", ["press/marks.py"]),
            ("press/tray_sensor", ["press/tray_sensor.py"]),
            ("spine_wdith_mm", ["press/binding.py"]),
            ("未确认的设备告警有多少？找 pending_count，不是待打印的作业数。", ["press/alerts.py"]),
            ("相同优先级时先打印哪一单？看 select_print_job 的排序条件。", ["press/queue.py"]),
            ("双面打印遇到奇数页，每份都要从正面开始，页数怎样折算成耗纸量？", ["press/sheets.py"]),
            (
                "Where is fits_paper_tray defined and called before sending a job?",
                ["press/preflight.py", "press/dispatch.py"],
            ),
            (
                "定位 duplex_sheet_count 和验证奇数页多份打印的回归测试。",
                ["press/sheets.py", "tests/test_sheets.py"],
            ),
            ("glacierCrevasseProbe", []),
            ("orchid_pollen_density", []),
        ],
    ),
    "harbor-ts": (
        {
            "port/berth.ts": (
                "export function chooseBerth(lengthM: number, spaces: number[]) {\n"
                "  // 留出两米安全余量，优先安排能停靠的最短泊位。\n"
                "  return spaces.filter(m => m >= lengthM + 2).sort((a, b) => a - b)[0];\n"
                "}\n"
            ),
            "port/departure.ts": (
                "export function departureSlot(epoch: number, step: number) {\n"
                "  return Math.ceil(epoch / step) * step;\n"
                "}\n"
            ),
            "port/arrival.ts": (
                "export function vesselETAMinutes(distanceNM: number, knots: number) {\n"
                "  return knots > 0 ? Math.ceil(60 * distanceNM / knots) : null;\n"
                "}\n"
            ),
            "port/pilot.ts": (
                "import { vesselETAMinutes } from './arrival';\n"
                "export function needsPilot(miles: number, speed: number) {\n"
                "  const eta = vesselETAMinutes(miles, speed);\n"
                "  return eta !== null && eta <= 45;\n"
                "}\n"
            ),
            "radio/ais.ts": (
                "export function decodeAISHeading(raw: number) {\n"
                "  return raw === 511 ? null : raw;\n"
                "}\n"
            ),
            "radio/callSign.ts": (
                "export const normalizeCallSign = (text: string) => text.trim().toUpperCase();\n"
            ),
            "fees/mooring.ts": (
                "export function dailyRate(tonnes: number) {\n"
                "  // 按吨位计收停泊费，不足一吨向上取整。\n"
                "  return Math.ceil(tonnes) * 8;\n"
                "}\n"
            ),
            "fees/pilot.ts": (
                "export function dailyRate(nightShift: boolean) {\n"
                "  return nightShift ? 180 : 120;\n"
                "}\n"
            ),
            "port/tideWindow.ts": (
                "export function underKeelClearance(depth: number, tide: number, draft: number) {\n"
                "  return depth + tide - draft;\n"
                "}\n"
            ),
            "tests/pilot.spec.ts": (
                "import { needsPilot } from '../port/pilot';\n"
                "export const checks = [needsPilot(9, 12), !needsPilot(9, 0)];\n"
            ),
        },
        [
            ("chooseberth", ["port/berth.ts"]),
            ("decode_ais_heading 里 511 代表什么？", ["radio/ais.ts"]),
            ("Find vessel_eta_minutes, the NM/knots conversion itself.", ["port/arrival.ts"]),
            ("port/tideWindow", ["port/tideWindow.ts"]),
            ("normalizeCallSgn", ["radio/callSign.ts"]),
            ("dailyRate for mooring fees, not pilot shifts", ["fees/mooring.ts"]),
            ("离港时间往上对齐下一个时段，departureSlot 在哪？", ["port/departure.ts"]),
            ("安排泊位要比船长多留两米，哪段逻辑避免占用过大的泊位？", ["port/berth.ts"]),
            (
                "从预计到港分钟数到 45 分钟内安排引航的判断，找两个函数。",
                ["port/arrival.ts", "port/pilot.ts"],
            ),
            ("needsPilot 的实现和零航速断言", ["port/pilot.ts", "tests/pilot.spec.ts"]),
            ("zygoteChromosomeAtlas", []),
            ("saxophone_reed_stiffness", []),
        ],
    ),
}

HOLDOUT = {
    "observatory-py": (
        {
            "imaging/dark.py": (
                "def subtract_dark_frame(signal, dark, seconds, reference_seconds):\n"
                "    # 暗电流随曝光时间缩放，校正后不允许负数。\n"
                "    return max(0, signal - dark * seconds / reference_seconds)\n"
            ),
            "imaging/flat.py": (
                "def normalize_flat_field(frame, median):\n"
                "    return [pixel / median for pixel in frame]\n"
            ),
            "imaging/reduce.py": (
                "from imaging.dark import subtract_dark_frame\n\n"
                "def calibrate_pixels(values, reference, exposure):\n"
                "    return [subtract_dark_frame(v, d, exposure, 60) for v, d in zip(values, reference)]\n"
            ),
            "imaging/quality.py": (
                "def reject_outlier(peak, saturation):\n    return peak >= saturation\n"
            ),
            "catalog/quality.py": (
                "def reject_outlier(measured, predicted, tolerance):\n"
                "    # 星表位置残差超过容差时移除匹配点。\n"
                "    return abs(measured - predicted) > tolerance\n"
            ),
            "catalog/coordinates.py": ("def wrap_ra_degrees(angle):\n    return angle % 360\n"),
            "formats/fits_header.py": (
                "def read_fits_exposure(cards):\n    return float(cards.get('EXPTIME', 0))\n"
            ),
            "formats/thumbnail.py": (
                "def stretch_preview(pixel, black, white):\n"
                "    return max(0, min(255, round(255 * (pixel - black) / (white - black))))\n"
            ),
            "observing/focus.py": (
                "def best_focus_position(samples):\n"
                "    # 选取星点半高全宽最小的调焦位置。\n"
                "    return min(samples, key=lambda sample: sample.fwhm).position\n"
            ),
            "tests/test_ra.py": (
                "from catalog.coordinates import wrap_ra_degrees\n\n"
                "def test_negative_ra():\n"
                "    assert wrap_ra_degrees(-1) == 359\n"
            ),
        },
        [
            ("normalizeflatfield", ["imaging/flat.py"]),
            ("readFITSExposure 遇到缺失的 EXPTIME 怎么处理？", ["formats/fits_header.py"]),
            ("wrapRADegrees 的取模运算", ["catalog/coordinates.py"]),
            ("catalog/quality", ["catalog/quality.py"]),
            ("stretch_prevew", ["formats/thumbnail.py"]),
            ("reject_outlier when a pixel peak reaches saturation", ["imaging/quality.py"]),
            ("星表位置匹配点的容差过滤在哪个模块？", ["catalog/quality.py"]),
            ("根据星点半高全宽挑出最合适的调焦位置", ["observing/focus.py"]),
            (
                "subtract_dark_frame 和逐像素调用它的批处理入口",
                ["imaging/dark.py", "imaging/reduce.py"],
            ),
            (
                "Find wrap_ra_degrees and its negative-angle test.",
                ["catalog/coordinates.py", "tests/test_ra.py"],
            ),
            ("coralReefBleaching", []),
            ("origami_crease_pattern", []),
        ],
    ),
    "mixdesk-ts": (
        {
            "audio/envelope.ts": (
                "export function fadeOutGain(frame: number, total: number) {\n"
                "  return Math.max(0, 1 - frame / total);\n"
                "}\n"
            ),
            "audio/trim.ts": (
                "export function firstAudibleFrame(samples: number[], floor: number) {\n"
                "  // 跳过开头的静音，负振幅也要参与判断。\n"
                "  return samples.findIndex(x => Math.abs(x) > floor);\n"
                "}\n"
            ),
            "audio/meter.ts": (
                "export function channelRMS(samples: number[]) {\n"
                "  if (!samples.length) return 0;\n"
                "  return Math.sqrt(samples.reduce((sum, v) => sum + v * v, 0) / samples.length);\n"
                "}\n"
            ),
            "ui/meter.ts": (
                "import { channelRMS } from '../audio/meter';\n"
                "export function meterBar(samples: number[]) {\n"
                "  return Math.min(100, Math.round(channelRMS(samples) * 100));\n"
                "}\n"
            ),
            "midi/velocity.ts": (
                "export const normalize = (velocity: number) => Math.max(0, Math.min(127, velocity)) / 127;\n"
            ),
            "midi/pitch.ts": (
                "export function midiNoteToHz(note: number) {\n"
                "  return 440 * Math.pow(2, (note - 69) / 12);\n"
                "}\n"
            ),
            "session/labels.ts": (
                "export const normalize = (label: string) => label.trim().replace(/\\s+/g, ' ');\n"
            ),
            "session/tempo.ts": (
                "export function beatDurationMs(bpm: number) {\n  return 60000 / bpm;\n}\n"
            ),
            "session/solo.ts": (
                "export function isTrackMuted(soloCount: number, solo: boolean, mute: boolean) {\n"
                "  // 显式静音优先；存在独奏轨时，其余轨道暂时不出声。\n"
                "  return mute || (soloCount > 0 && !solo);\n"
                "}\n"
            ),
            "tests/pitch.spec.ts": (
                "import { midiNoteToHz } from '../midi/pitch';\n"
                "export const concertA = midiNoteToHz(69) === 440;\n"
            ),
        },
        [
            ("firstaudibleframe", ["audio/trim.ts"]),
            ("fade_out_gain 的线性衰减", ["audio/envelope.ts"]),
            ("channel_rms 空输入返回什么？查计算函数。", ["audio/meter.ts"]),
            ("ui/meter.ts", ["ui/meter.ts"]),
            ("beatDuratonMs", ["session/tempo.ts"]),
            (
                "normalize should clamp MIDI velocity to 127, not clean a label",
                ["midi/velocity.ts"],
            ),
            ("轨道名称中相邻空白压成一个空格的 normalize", ["session/labels.ts"]),
            ("存在独奏轨时，哪些轨道会被暂时静音？", ["session/solo.ts"]),
            (
                "Trace channelRMS from its calculation to the UI meterBar.",
                ["audio/meter.ts", "ui/meter.ts"],
            ),
            (
                "midi_note_to_hz 和校验 69 号音对应 440 Hz 的测试",
                ["midi/pitch.ts", "tests/pitch.spec.ts"],
            ),
            ("basaltPorosityIndex", []),
            ("kangaroo_habitat_zones", []),
        ],
    ),
}
