from __future__ import annotations

import difflib
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import cv2
import mss
import numpy as np

from .config import SlotRect
from .resg_api import AugmentInfo

logger = logging.getLogger("resg_helper.vision")


_PS_OCR_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await-WinRT($winRtTask, $resultType) {
    $netTask = $asTaskGeneric.MakeGenericMethod($resultType).Invoke($null, @($winRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

$ocrEngine = $null
try {
    $lang = [Windows.Globalization.Language]::new('zh-Hans-CN')
    if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($lang)) {
        $ocrEngine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
    }
} catch {}
if ($null -eq $ocrEngine) {
    $ocrEngine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
}

Write-Output '{"ready":true}'
[Console]::Out.Flush()

while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    $path = $line.Trim()
    if ($path -eq '__EXIT__') { break }
    if ($path -eq '') { continue }
    $stream = $null
    $bitmap = $null
    try {
        $file = Await-WinRT ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
        $stream = Await-WinRT ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $decoder = Await-WinRT ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Await-WinRT ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $result = Await-WinRT ($ocrEngine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $items = @()
        foreach ($l in $result.Lines) {
            $minX = 999999.0; $minY = 999999.0; $maxX = 0.0; $maxY = 0.0
            foreach ($w in $l.Words) {
                $r = $w.BoundingRect
                if ($r.X -lt $minX) { $minX = $r.X }
                if ($r.Y -lt $minY) { $minY = $r.Y }
                if (($r.X + $r.Width) -gt $maxX) { $maxX = $r.X + $r.Width }
                if (($r.Y + $r.Height) -gt $maxY) { $maxY = $r.Y + $r.Height }
            }
            if ($maxX -le $minX) { $minX = 0; $minY = 0; $maxX = 0; $maxY = 0 }
            $items += @{
                text = $l.Text
                x = [math]::Round($minX, 1)
                y = [math]::Round($minY, 1)
                w = [math]::Round($maxX - $minX, 1)
                h = [math]::Round($maxY - $minY, 1)
            }
        }
        $obj = @{ ok = $true; items = $items }
        Write-Output ($obj | ConvertTo-Json -Depth 4 -Compress)
    } catch {
        $errMsg = $_.Exception.Message
        if ($null -ne $_.Exception.InnerException) {
            $errMsg = $errMsg + ' | ' + $_.Exception.InnerException.Message
        }
        $obj = @{ ok = $false; error = $errMsg; items = @() }
        Write-Output ($obj | ConvertTo-Json -Compress)
    } finally {
        if ($null -ne $bitmap) { try { $bitmap.Dispose() } catch {} }
        if ($null -ne $stream) { try { $stream.Dispose() } catch {} }
    }
    [Console]::Out.Flush()
}
"""


def _normalize_text(text: str) -> str:
    return re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", text or "").lower()


def _char_bigrams(s: str) -> set:
    if len(s) < 2:
        return {s} if s else set()
    return {s[i : i + 2] for i in range(len(s) - 1)}


def _similarity(query_norm: str, target_norm: str) -> float:
    if not query_norm or not target_norm:
        return 0.0
    if target_norm == query_norm:
        return 1.0
    if target_norm in query_norm:
        extra = len(query_norm) - len(target_norm)
        length_ratio = len(target_norm) / max(len(query_norm), 1)
        # Only boost substring match when query is close in length to target (avoids 2-char
        # names like "属性" false-matching long card description sentences).
        if extra <= 2 or (len(target_norm) >= 4 and length_ratio >= 0.55):
            return 0.92 + 0.08 * min(length_ratio, 1.0)
    if query_norm in target_norm and len(query_norm) >= 2:
        return 0.80 * (len(query_norm) / len(target_norm))

    seq = difflib.SequenceMatcher(None, query_norm, target_norm).ratio()
    b1 = _char_bigrams(query_norm)
    b2 = _char_bigrams(target_norm)
    dice = (2.0 * len(b1 & b2)) / (len(b1) + len(b2)) if (b1 and b2) else 0.0
    return 0.65 * seq + 0.35 * dice


def _has_bang(text: str) -> bool:
    return "！" in text or "!" in text


@dataclass
class OcrBox:
    text: str
    x: float
    y: float
    w: float
    h: float

    @property
    def cx(self) -> float:
        return self.x + self.w * 0.5

    @property
    def cy(self) -> float:
        return self.y + self.h * 0.5


class WinRtOcrWorker:
    """Persistent Windows built-in WinRT OCR worker (Chinese Simplified + English) with bounding boxes."""

    def __init__(self, startup_timeout: float = 10.0, recognize_timeout: float = 4.5) -> None:
        self._proc: Optional[subprocess.Popen] = None
        self._out_queue: queue.Queue[Optional[str]] = queue.Queue()
        self._lock = threading.Lock()
        self._seq = 0
        self._startup_timeout = startup_timeout
        self._recognize_timeout = recognize_timeout
        self._tmp_dir = Path(tempfile.gettempdir()) / f"resg_helper_ocr_{os.getpid()}"
        self._tmp_dir.mkdir(parents=True, exist_ok=True)
        self._script_path = self._tmp_dir / "ocr_worker_v2.ps1"
        self._script_path.write_text(_PS_OCR_SCRIPT, encoding="utf-8")

    @staticmethod
    def _stdout_reader(stream, out_q: queue.Queue) -> None:
        try:
            for line in stream:
                out_q.put(line)
        except Exception:
            pass
        finally:
            out_q.put(None)

    def _stop_proc_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.write("__EXIT__\n")
                    proc.stdin.flush()
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            try:
                if proc.stdout:
                    proc.stdout.close()
            except Exception:
                pass

    def _readline_locked(self, timeout: float) -> str:
        try:
            item = self._out_queue.get(timeout=timeout)
            return item if isinstance(item, str) else ""
        except queue.Empty:
            logger.warning("WinRT OCR worker timed out after %.1fs; restarting worker", timeout)
            self._stop_proc_locked()
            return ""

    def _ensure_started(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        self._stop_proc_locked()
        try:
            self._tmp_dir.mkdir(parents=True, exist_ok=True)
            if not self._script_path.exists():
                self._script_path.write_text(_PS_OCR_SCRIPT, encoding="utf-8")

            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            self._out_queue = queue.Queue()
            proc = subprocess.Popen(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(self._script_path),
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                startupinfo=startupinfo,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self._proc = proc
            if proc.stdout is not None:
                threading.Thread(
                    target=self._stdout_reader,
                    args=(proc.stdout, self._out_queue),
                    daemon=True,
                ).start()
            ready_line = self._readline_locked(self._startup_timeout)
            if '"ready":true' in ready_line:
                return True
            logger.warning("WinRT OCR worker did not become ready (got: %r)", ready_line[:120])
        except Exception as exc:
            logger.warning("Failed to start WinRT OCR worker: %s", exc)
        self._stop_proc_locked()
        return False

    def recognize_boxes(self, img_bgr: np.ndarray, tag: str = "band") -> List[OcrBox]:
        """Run OCR on a BGR numpy image and return recognized text lines with pixel boxes."""
        with self._lock:
            if not self._ensure_started():
                return []
            self._seq = (self._seq + 1) % 32
            tmp_file = self._tmp_dir / f"{tag}_{self._seq}.png"
            ok, buf = cv2.imencode(".png", img_bgr)
            if not ok:
                return []
            tmp_file.write_bytes(buf.tobytes())

            try:
                assert self._proc is not None and self._proc.stdin
                self._proc.stdin.write(str(tmp_file) + "\n")
                self._proc.stdin.flush()
                out_line = self._readline_locked(self._recognize_timeout)
                if not out_line:
                    self._stop_proc_locked()
                    return []
                payload = json.loads(out_line)
                if payload.get("ok"):
                    raw_items = payload.get("items") or []
                    if isinstance(raw_items, dict):
                        raw_items = [raw_items]
                    boxes: List[OcrBox] = []
                    for it in raw_items:
                        if not isinstance(it, dict):
                            continue
                        txt = str(it.get("text", "")).strip()
                        if txt:
                            boxes.append(
                                OcrBox(
                                    text=txt,
                                    x=float(it.get("x", 0)),
                                    y=float(it.get("y", 0)),
                                    w=float(it.get("w", 0)),
                                    h=float(it.get("h", 0)),
                                )
                            )
                    return boxes
                err_msg = payload.get("error")
                if err_msg:
                    logger.warning("WinRT OCR error: %s", err_msg)
            except Exception as exc:
                logger.warning("WinRT OCR recognize_boxes exception: %s", exc)
                self._stop_proc_locked()
            return []

    def recognize_bgr(self, img_bgr: np.ndarray, slot_idx: int = 0) -> List[str]:
        return [b.text for b in self.recognize_boxes(img_bgr, tag=f"slot_{slot_idx}")]

    def close(self) -> None:
        with self._lock:
            self._stop_proc_locked()
            shutil.rmtree(self._tmp_dir, ignore_errors=True)


@dataclass
class SlotMatch:
    slot_index: int
    augment_id: Optional[int]
    score: float
    raw_lines: List[str]
    source: str  # "ocr" | "none"


@dataclass
class AdaptiveScanResult:
    layout_count: int  # 3 or 4
    active_slots: List[SlotRect]
    matches: List[SlotMatch]


class AugmentRecognizer:
    """
    Auto-adaptive 3-card / 4-card augment recognizer.
    Uses a single wide WinRT OCR pass with bounding boxes to detect whether 3 or 4
    augment cards are currently on screen, then maps every card to its RESG augment ID.
    """

    def __init__(self) -> None:
        self._ocr = WinRtOcrWorker()
        self._aug_index: List[Tuple[int, str, str]] = []  # (id, raw_name, norm_name)

    def close(self) -> None:
        self._ocr.close()

    def update_augments(self, augments: Dict[int, AugmentInfo]) -> None:
        self._aug_index = [
            (aid, aug.name, _normalize_text(aug.name))
            for aid, aug in augments.items()
            if aug.name and len(_normalize_text(aug.name)) >= 2
        ]

    @staticmethod
    def _preprocess_for_ocr(crop_bgr: np.ndarray, scale_override: Optional[float] = None) -> Tuple[np.ndarray, float]:
        """Upscale and boost contrast of bright text on dark Hextech card background."""
        h, w = crop_bgr.shape[:2]
        if h < 10 or w < 10:
            return crop_bgr, 1.0
        if scale_override is not None:
            scale = scale_override
        else:
            scale = 2.0 if w < 450 else (1.5 if w < 1000 else 1.25)
        resized = cv2.resize(crop_bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        lab = cv2.cvtColor(resized, cv2.COLOR_BGR2LAB)
        l_ch, a_ch, b_ch = cv2.split(lab)
        clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8))
        l_ch = clahe.apply(l_ch)
        enhanced = cv2.cvtColor(cv2.merge((l_ch, a_ch, b_ch)), cv2.COLOR_LAB2BGR)
        return enhanced, scale

    def match_lines_to_augment(
        self,
        lines: List[str],
        line_weights: Optional[List[float]] = None,
    ) -> Tuple[Optional[int], float]:
        if not lines or not self._aug_index:
            return None, 0.0

        weights = line_weights if (line_weights and len(line_weights) == len(lines)) else [1.0] * len(lines)
        candidates: List[Tuple[str, str, float]] = []  # (raw_text, norm_text, weight)
        for line, w in zip(lines, weights):
            norm = _normalize_text(line)
            if len(norm) >= 2:
                candidates.append((line, norm, w))
        for i in range(len(lines) - 1):
            raw_pair = lines[i] + lines[i + 1]
            pair = _normalize_text(raw_pair)
            if 2 <= len(pair) <= 18:
                candidates.append((raw_pair, pair, min(weights[i], weights[i + 1])))

        best_id: Optional[int] = None
        best_rank: float = 0.0
        best_score: float = 0.0

        for raw_cand, cand, weight in candidates:
            cand_bang = _has_bang(raw_cand)
            for aid, raw_target, target_norm in self._aug_index:
                sc = _similarity(cand, target_norm)
                if sc >= 0.92 and len(target_norm) >= 3:
                    sc = min(1.0, sc + 0.015)
                weighted = sc * weight
                # Disambiguate pairs like "罪恶快感！" vs "罪恶快感" using raw punctuation
                punct_bonus = 0.004 if (sc >= 0.95 and cand_bang == _has_bang(raw_target)) else 0.0
                rank = weighted + punct_bonus
                if rank > best_rank:
                    best_rank = rank
                    best_score = min(1.0, weighted)
                    best_id = aid

        return best_id, best_score

    def _assign_boxes_to_slots(
        self,
        boxes_norm: List[Tuple[OcrBox, float, float]],
        slots: List[SlotRect],
        min_score: float,
    ) -> List[SlotMatch]:
        """Group normalized OCR boxes into each SlotRect and match each slot to its best augment."""
        slot_boxes: List[List[Tuple[OcrBox, float, float]]] = [[] for _ in slots]
        for box, nx, ny in boxes_norm:
            for idx, s in enumerate(slots):
                # Allow slight vertical tolerance around calibrated box
                if (s.x - 0.015) <= nx <= (s.x + s.w + 0.015) and (s.y - 0.03) <= ny <= (s.y + s.h + 0.03):
                    slot_boxes[idx].append((box, nx, ny))
                    break

        matches: List[SlotMatch] = []
        for idx, items in enumerate(slot_boxes):
            # Sort top-to-bottom, left-to-right within each card so wrapped titles join in order
            items.sort(key=lambda it: (round(it[2], 3), it[1]))
            s = slots[idx]
            lines: List[str] = []
            weights: List[float] = []
            for box, _nx, ny in items:
                lines.append(box.text)
                rel_y = (ny - s.y) / max(s.h, 1e-6)
                # Title text sits in upper-middle band; mildly de-weight description lines below
                weights.append(1.0 if 0.10 <= rel_y <= 0.65 else 0.92)

            aid, score = self.match_lines_to_augment(lines, line_weights=weights)
            if aid is not None and score >= min_score:
                matches.append(SlotMatch(idx, aid, score, lines, "ocr"))
            else:
                matches.append(SlotMatch(idx, None, score, lines, "none"))
        return matches

    def _recognize_single_slot(
        self,
        full_bgr: np.ndarray,
        slot: SlotRect,
        slot_idx: int,
        min_score: float,
    ) -> SlotMatch:
        img_h, img_w = full_bgr.shape[:2]
        x1 = max(0, int(slot.x * img_w))
        y1 = max(0, int(slot.y * img_h))
        x2 = min(img_w, int((slot.x + slot.w) * img_w))
        y2 = min(img_h, int((slot.y + slot.h) * img_h))
        crop = full_bgr[y1:y2, x1:x2]
        if crop.size == 0:
            return SlotMatch(slot_idx, None, 0.0, [], "none")

        ch = crop.shape[0]
        title_band = crop[int(ch * 0.12) : int(ch * 0.72), :]
        processed, _ = self._preprocess_for_ocr(title_band if title_band.size > 0 else crop)
        lines = self._ocr.recognize_bgr(processed, slot_idx=slot_idx)
        aid, score = self.match_lines_to_augment(lines)

        if score < min_score and title_band.size > 0:
            processed_full, _ = self._preprocess_for_ocr(crop)
            lines_full = self._ocr.recognize_bgr(processed_full, slot_idx=slot_idx)
            aid2, score2 = self.match_lines_to_augment(lines_full)
            if score2 > score:
                aid, score, lines = aid2, score2, lines_full

        if aid is not None and score >= min_score:
            return SlotMatch(slot_idx, aid, score, lines, "ocr")
        return SlotMatch(slot_idx, None, score, lines, "none")

    def recognize_from_image(
        self,
        full_bgr: np.ndarray,
        slots: List[SlotRect],
        min_score: float = 0.62,
    ) -> List[SlotMatch]:
        """Recognize augments in a fixed list of SlotRects (3 or 4 slots)."""
        return [
            self._recognize_single_slot(full_bgr, s, idx, min_score)
            for idx, s in enumerate(slots)
        ]

    def recognize_adaptive(
        self,
        full_bgr: np.ndarray,
        slots_3: List[SlotRect],
        slots_4: List[SlotRect],
        min_score: float = 0.62,
    ) -> AdaptiveScanResult:
        """
        Single-pass wide OCR with bounding boxes that automatically detects
        whether 3 or 4 augment cards are currently displayed on screen.
        """
        img_h, img_w = full_bgr.shape[:2]
        all_slots = list(slots_3) + list(slots_4)

        # Compute union ROI covering both 3-card and 4-card layouts (focusing on title band)
        ux1 = max(0.0, min(s.x for s in all_slots) - 0.01)
        ux2 = min(1.0, max(s.x + s.w for s in all_slots) + 0.01)
        uy1 = max(0.0, min(s.y for s in all_slots) + 0.02)
        uy2 = min(1.0, max(s.y + s.h * 0.78 for s in all_slots))

        px1, py1 = int(ux1 * img_w), int(uy1 * img_h)
        px2, py2 = int(ux2 * img_w), int(uy2 * img_h)
        band = full_bgr[py1:py2, px1:px2]

        boxes_norm: List[Tuple[OcrBox, float, float]] = []
        if band.size > 0:
            proc, scale = self._preprocess_for_ocr(band, scale_override=1.35)
            boxes = self._ocr.recognize_boxes(proc, tag="wide")
            for b in boxes:
                # Map box center back to full-screen normalized coordinates
                nx = (px1 + (b.cx / scale)) / max(img_w, 1)
                ny = (py1 + (b.cy / scale)) / max(img_h, 1)
                boxes_norm.append((b, nx, ny))

        m3 = self._assign_boxes_to_slots(boxes_norm, slots_3, min_score)
        m4 = self._assign_boxes_to_slots(boxes_norm, slots_4, min_score)

        distinct3 = {m.augment_id for m in m3 if m.augment_id is not None}
        distinct4 = {m.augment_id for m in m4 if m.augment_id is not None}
        score3 = sum(m.score for m in m3 if m.augment_id is not None)
        score4 = sum(m.score for m in m4 if m.augment_id is not None)

        # Prefer 4-card layout if it captures more distinct augments (e.g. 4 hits vs 2-3 hits),
        # or ties with stronger total score AND has outer card detections (slot 0 or slot 3).
        has_outer_4 = (m4[0].augment_id is not None) or (m4[-1].augment_id is not None)
        choose_4 = (len(distinct4) > len(distinct3)) or (
            len(distinct4) == len(distinct3) and len(distinct4) >= 2 and has_outer_4 and score4 > score3 + 0.08
        )

        if choose_4:
            chosen_slots = slots_4
            chosen_matches = m4
            count = 4
        else:
            chosen_slots = slots_3
            chosen_matches = m3
            count = 3

        # Focused retry ONLY on missed slot(s) if at least 2 other cards already matched
        found_count = sum(1 for m in chosen_matches if m.augment_id is not None)
        if 2 <= found_count < len(chosen_slots):
            for idx, m in enumerate(chosen_matches):
                if m.augment_id is None:
                    retried = self._recognize_single_slot(full_bgr, chosen_slots[idx], idx, min_score)
                    if retried.augment_id is not None:
                        chosen_matches[idx] = retried

        return AdaptiveScanResult(
            layout_count=count,
            active_slots=chosen_slots,
            matches=chosen_matches,
        )

    def scan_screen_adaptive(
        self,
        slots_3: List[SlotRect],
        slots_4: List[SlotRect],
        monitor_index: int = 1,
        min_score: float = 0.62,
    ) -> Tuple[AdaptiveScanResult, Tuple[int, int, int, int]]:
        """
        Capture the target monitor and run auto-adaptive 3/4-card augment recognition.
        Returns (AdaptiveScanResult, (mon_left, mon_top, mon_width, mon_height)).
        """
        with mss.mss() as sct:
            monitors = sct.monitors
            idx = monitor_index if 1 <= monitor_index < len(monitors) else 1
            mon = monitors[idx]
            raw = np.asarray(sct.grab(mon))
            bgr = cv2.cvtColor(raw, cv2.COLOR_BGRA2BGR)
            geom = (int(mon["left"]), int(mon["top"]), int(mon["width"]), int(mon["height"]))

        result = self.recognize_adaptive(bgr, slots_3, slots_4, min_score=min_score)
        return result, geom
