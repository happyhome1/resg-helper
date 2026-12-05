from __future__ import annotations

import base64
import ctypes
import logging
import re
import subprocess
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

import httpx

logger = logging.getLogger("resg_helper.lol_detector")

PHASE_LABELS = {
    "None": "大厅空闲",
    "Lobby": "房间组队中",
    "Matchmaking": "匹配队列中",
    "ReadyCheck": "找到对局",
    "ChampSelect": "英雄选择中",
    "GameStart": "正在进入游戏",
    "InProgress": "对局进行中",
    "Reconnect": "等待重连",
    "WaitingForStats": "结算中",
    "PreEndOfGame": "对局即将结束",
    "EndOfGame": "对局已结束",
}

# Win32 Toolhelp32 structures for fast, zero-PowerShell process discovery
_TH32CS_SNAPPROCESS = 0x00000002
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


_kernel32 = ctypes.windll.kernel32
_kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
_kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
_kernel32.Process32FirstW.restype = wintypes.BOOL
_kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
_kernel32.Process32NextW.restype = wintypes.BOOL
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL
_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
_kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL


def _find_process_pids(exe_name: str) -> List[int]:
    """Fast (<1ms) Win32 process enumeration without spawning powershell.exe."""
    target = exe_name.lower()
    pids: List[int] = []
    snap = _kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snap or snap == _INVALID_HANDLE_VALUE:
        return pids
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        if _kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            while True:
                if entry.szExeFile.lower() == target:
                    pids.append(int(entry.th32ProcessID))
                if not _kernel32.Process32NextW(snap, ctypes.byref(entry)):
                    break
    finally:
        _kernel32.CloseHandle(snap)
    return pids


def _get_process_exe_dir(pid: int) -> Optional[Path]:
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return Path(buf.value).parent
    except Exception:
        pass
    finally:
        _kernel32.CloseHandle(handle)
    return None


def _parse_lockfile(lockfile_path: Path) -> Tuple[Optional[int], Optional[str]]:
    """Parse Riot LCU lockfile format: LeagueClient:pid:port:password:https."""
    try:
        if not lockfile_path.exists():
            return None, None
        content = lockfile_path.read_text(encoding="utf-8", errors="ignore").strip()
        parts = content.split(":")
        if len(parts) >= 4 and parts[2].isdigit() and parts[3]:
            return int(parts[2]), parts[3]
    except Exception:
        pass
    return None, None


@dataclass
class GameState:
    connected: bool = False
    in_game: bool = False
    phase: str = "None"
    phase_label: str = "未检测到英雄联盟"
    champion_id: Optional[int] = None
    champion_hint: str = ""  # alias or Chinese name from Live Client Data
    source: str = ""  # "LCU" | "LiveClient" | ""
    game_mode: str = ""  # e.g. "ARAM", "KIWI", "CHERRY", "CLASSIC"
    lcu_permission_denied: bool = False


class LolDetector:
    """
    Safe, read-only League of Legends state & active champion detector.
    Uses ONLY Riot's official local APIs:
      1. Live Client Data API (https://127.0.0.1:2999/liveclientdata/allgamedata)
      2. LCU Local API (lockfile or LeagueClientUx.exe --app-port & --remoting-auth-token)
    Never reads game memory or injects DLLs.
    """

    def __init__(self) -> None:
        self._lcu_port: Optional[int] = None
        self._lcu_token: Optional[str] = None
        self._last_proc_scan: float = 0.0
        self._lcu_permission_denied: bool = False
        self._lock = threading.Lock()
        self._http = httpx.Client(verify=False, timeout=1.5)

    def close(self) -> None:
        with self._lock:
            try:
                self._http.close()
            except Exception:
                pass

    def _discover_lcu(self) -> Tuple[Optional[int], Optional[str]]:
        if self._lcu_port and self._lcu_token:
            return self._lcu_port, self._lcu_token

        now = time.time()
        if now - self._last_proc_scan < 5.0:
            return None, None
        self._last_proc_scan = now
        self._lcu_permission_denied = False

        # 1. Fast Win32 check: don't spawn PowerShell at all if LeagueClientUx.exe isn't running!
        pids = _find_process_pids("LeagueClientUx.exe")
        if not pids:
            return None, None

        # 2. Try reading LCU lockfile next to LeagueClientUx.exe (works even when UAC hides cmdline)
        for pid in pids:
            exe_dir = _get_process_exe_dir(pid)
            if exe_dir:
                for cand in (exe_dir / "lockfile", exe_dir.parent / "lockfile"):
                    port, token = _parse_lockfile(cand)
                    if port and token:
                        self._lcu_port = port
                        self._lcu_token = token
                        return port, token

        # 3. Fallback: Query LeagueClientUx.exe command line via Windows CIM
        try:
            cmd = [
                "powershell",
                "-NoProfile",
                "-WindowStyle",
                "Hidden",
                "-Command",
                "(Get-CimInstance Win32_Process -Filter \"Name='LeagueClientUx.exe'\" | Select-Object -First 1 -ExpandProperty CommandLine)",
            ]
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=3.0,
                startupinfo=startupinfo,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            cmdline = (res.stdout or "").strip()
            if cmdline:
                m_port = re.search(r"--app-port=(\d+)", cmdline)
                m_tok = re.search(r"--remoting-auth-token=([\w\-]+)", cmdline)
                if m_port and m_tok:
                    self._lcu_port = int(m_port.group(1))
                    self._lcu_token = m_tok.group(1)
                    return self._lcu_port, self._lcu_token
            else:
                # Process exists but CommandLine is empty -> typical UAC elevation mismatch (e.g. WeGame)
                self._lcu_permission_denied = True
        except Exception as exc:
            logger.debug("LCU discovery failed: %s", exc)
        return None, None

    def _lcu_get(self, path: str):
        port, token = self._discover_lcu()
        if not port or not token:
            return None
        auth = base64.b64encode(f"riot:{token}".encode("utf-8")).decode("ascii")
        try:
            with self._lock:
                if self._http.is_closed:
                    return None
                resp = self._http.get(
                    f"https://127.0.0.1:{port}{path}",
                    headers={"Authorization": f"Basic {auth}"},
                )
            if resp.status_code == 200:
                return resp.json()
            if resp.status_code in (401, 403):
                self._lcu_port = None
                self._lcu_token = None
        except Exception:
            self._lcu_port = None
            self._lcu_token = None
        return None

    @staticmethod
    def _find_active_player(active: dict, all_players: list) -> Optional[dict]:
        """Match activePlayer inside allPlayers with strict riotId priority (avoids same-name #tag collisions)."""
        active_riot_id = str(active.get("riotId", "")).strip().lower()
        active_summ = str(active.get("summonerName", "")).strip().lower()
        active_game_name = str(active.get("riotIdGameName", "")).strip().lower()

        if active_riot_id:
            for p in all_players:
                if str(p.get("riotId", "")).strip().lower() == active_riot_id:
                    return p
        if active_summ:
            for p in all_players:
                if str(p.get("summonerName", "")).strip().lower() == active_summ:
                    return p
        if active_game_name:
            for p in all_players:
                if str(p.get("riotIdGameName", "")).strip().lower() == active_game_name:
                    return p
        return None

    def _poll_live_client(self) -> Optional[GameState]:
        """Poll official in-game Live Client Data API on port 2999."""
        try:
            with self._lock:
                if self._http.is_closed:
                    return None
                resp = self._http.get("https://127.0.0.1:2999/liveclientdata/allgamedata")
            if resp.status_code != 200:
                return None
            data = resp.json()
            active = data.get("activePlayer") or {}
            all_players = data.get("allPlayers") or []
            game_mode = str((data.get("gameData") or {}).get("gameMode", "")).strip().upper()

            champ_hint = ""
            matched = self._find_active_player(active, all_players)
            if matched is not None:
                # rawChampionName is like "game_character_displayname_Yasuo" -> "Yasuo"
                raw_name = str(matched.get("rawChampionName", ""))
                if "displayname_" in raw_name:
                    champ_hint = raw_name.split("displayname_", 1)[1]
                else:
                    champ_hint = str(matched.get("championName", ""))

            label = "对局进行中（局内已连接）"
            if game_mode == "CLASSIC":
                label = "召唤师峡谷对局中（已暂停海克斯自动识别）"
            return GameState(
                connected=True,
                in_game=True,
                phase="InProgress",
                phase_label=label,
                champion_id=None,
                champion_hint=champ_hint,
                source="LiveClient",
                game_mode=game_mode,
            )
        except Exception:
            return None

    def poll(self) -> GameState:
        """Return current League client / in-game status and detected champion."""
        # 1. Prefer Live Client Data when actively inside a match
        live = self._poll_live_client()
        if live is not None:
            return live

        # 2. Otherwise query LCU (lobby / champ select / loading)
        phase = self._lcu_get("/lol-gameflow/v1/gameflow-phase")
        if not isinstance(phase, str):
            return GameState(lcu_permission_denied=self._lcu_permission_denied)

        state = GameState(
            connected=True,
            in_game=(phase == "InProgress"),
            phase=phase,
            phase_label=PHASE_LABELS.get(phase, phase),
            source="LCU",
        )

        if phase == "ChampSelect":
            session = self._lcu_get("/lol-champ-select/v1/session")
            if isinstance(session, dict):
                local_cell = session.get("localPlayerCellId")
                for member in session.get("myTeam") or []:
                    if member.get("cellId") == local_cell:
                        cid = int(member.get("championId") or 0)
                        if cid <= 0:
                            cid = int(member.get("championPickIntent") or 0)
                        if cid > 0:
                            state.champion_id = cid
                        break

        elif phase in ("InProgress", "GameStart"):
            # Try extracting championId from gameflow session if LiveClient hasn't opened yet
            session = self._lcu_get("/lol-gameflow/v1/session")
            current_summoner = self._lcu_get("/lol-summoner/v1/current-summoner")
            if isinstance(session, dict) and isinstance(current_summoner, dict):
                puuid = current_summoner.get("puuid")
                summ_id = current_summoner.get("summonerId")
                game_data = session.get("gameData") or {}
                found_cid = 0
                for team_key in ("teamOne", "teamTwo"):
                    for p in game_data.get(team_key) or []:
                        if (puuid and p.get("puuid") == puuid) or (
                            summ_id and p.get("summonerId") == summ_id
                        ):
                            found_cid = int(p.get("championId") or 0)
                            break
                    if found_cid > 0:
                        break
                if found_cid > 0:
                    state.champion_id = found_cid

        return state
