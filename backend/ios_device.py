"""Persistent iOS location simulation client built on pymobiledevice3 Python APIs.

Design principles:
- Uses pymobiledevice3's async Python API directly (RemoteServiceDiscoveryService +
  DvtProvider + LocationSimulation) over a single persistent connection for the entire run.
  Never spawns per-second CLI subprocesses.
- Supports iOS 17+ via ``tunneld`` (default 127.0.0.1:49151) and automatically falls back
  to USB lockdown DVT / DtSimulateLocation for iOS < 17 devices.
- Guarantees automatic location restoration (``clear()``) on stop, error, or process exit.
"""

from __future__ import annotations

import asyncio
import logging
import os
import platform
import subprocess
import sys
from contextlib import suppress
from typing import Any, Optional

from packaging.version import Version

from backend.models import DeviceInfo, DeviceStatusResponse

logger = logging.getLogger(__name__)

TUNNELD_HOST = os.environ.get("TUNNELD_HOST", "127.0.0.1")
TUNNELD_PORT = int(os.environ.get("TUNNELD_PORT", "49151"))
TUNNELD_ADDRESS = (TUNNELD_HOST, TUNNELD_PORT)


def _friendly_ios_error(exc: Exception) -> str:
    """Translate pymobiledevice3 exceptions into clear Chinese troubleshooting guidance."""
    name = type(exc).__name__
    msg = str(exc)
    low = f"{name} {msg}".lower()

    if "tunneld" in low:
        return (
            f"无法连接到 tunneld 服务（{TUNNELD_HOST}:{TUNNELD_PORT}）。"
            "iOS 17+ 需要先以管理员/root 权限运行 `pymobiledevice3 remote tunneld`。"
        )
    if "developermode" in low or "developer mode" in low:
        return (
            "iPhone 尚未开启「开发者模式」。请前往 iPhone「设置 → 隐私与安全性 → 开发者模式」"
            "开启并重启手机后重试。"
        )
    if "notmounted" in low or "invalidservice" in low or "startservice" in low or "dtservicehub" in low:
        return (
            "无法启动 iOS 开发者定位服务（可能是开发者镜像未挂载或未开启开发者模式）。"
            "请确认已开启开发者模式、手机已解锁并信任此电脑，或执行 `pymobiledevice3 mounter auto-mount`。"
        )
    if "passcode" in low or "locked" in low:
        return "iPhone 当前处于锁屏状态，请先解锁屏幕并在弹窗中点击「信任此电脑」。"
    if "notpaired" in low or "pair" in low:
        return "设备尚未完成配对，请解锁 iPhone 并在弹出提示时点击「信任」。"
    if "usbmux" in low:
        return (
            "无法连接 Apple Mobile Device 服务（usbmuxd）。"
            "Windows 请确保已安装 Apple Devices（或 iTunes）并保持后台服务运行。"
        )
    return f"iOS 设备通信失败（{name}）：{msg}"


class IOSLocationSession:
    """Persistent connection holding an open LocationSimulation channel to one iOS device."""

    def __init__(self, udid: Optional[str] = None) -> None:
        self.requested_udid = udid
        self.connected_udid: Optional[str] = None
        self.transport: Optional[str] = None
        self._rsd: Any = None
        self._lockdown: Any = None
        self._dvt: Any = None
        self._loc_sim: Any = None
        self._dt_sim: Any = None
        self._lock = asyncio.Lock()
        self._closed = False
        self._has_simulated = False

    async def connect(self) -> str:
        """Open a persistent LocationSimulation channel (iOS 17+ RSD via tunneld, or iOS <17 USB)."""
        from pymobiledevice3.exceptions import (
            InvalidServiceError,
            StartServiceError,
            TunneldConnectionError,
        )
        from pymobiledevice3.lockdown import create_using_usbmux
        from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
        from pymobiledevice3.services.dvt.instruments.location_simulation import LocationSimulation
        from pymobiledevice3.services.mobile_image_mounter import auto_mount
        from pymobiledevice3.services.simulate_location import DtSimulateLocation
        from pymobiledevice3.tunneld.api import get_tunneld_device_by_udid, get_tunneld_devices

        # 1. Try iOS 17+ via tunneld (RSD -> DvtProvider -> LocationSimulation)
        rsd = None
        tunneld_unreachable = False
        try:
            if self.requested_udid:
                rsd = await get_tunneld_device_by_udid(self.requested_udid, TUNNELD_ADDRESS)
            else:
                rsds = await get_tunneld_devices(TUNNELD_ADDRESS)
                if rsds:
                    rsd = rsds[0]
                    for extra in rsds[1:]:
                        with suppress(Exception):
                            await extra.close()
        except TunneldConnectionError:
            tunneld_unreachable = True

        if rsd is not None:
            self._rsd = rsd
            self.connected_udid = getattr(rsd, "udid", None) or self.requested_udid or "unknown"
            self.transport = "tunneld-rsd"
            try:
                await self._open_dvt_location(rsd, DvtProvider, LocationSimulation)
                return self.connected_udid
            except (InvalidServiceError, StartServiceError):
                # Attempt automatic developer disk image mount once, then retry DVT
                logger.info("DVT service unavailable on %s; attempting DDI auto_mount...", self.connected_udid)
                try:
                    await auto_mount(rsd)
                    await self._open_dvt_location(rsd, DvtProvider, LocationSimulation)
                    return self.connected_udid
                except Exception as retry_exc:
                    await self.close_without_clear()
                    raise RuntimeError(_friendly_ios_error(retry_exc)) from retry_exc
            except Exception as exc:
                await self.close_without_clear()
                raise RuntimeError(_friendly_ios_error(exc)) from exc

        # 2. Fallback: check USB lockdown (for iOS < 17, or give clear iOS 17+ tunneld error)
        try:
            lockdown = await create_using_usbmux(serial=self.requested_udid)
        except Exception as exc:
            if tunneld_unreachable:
                raise RuntimeError(
                    f"未检测到运行中的 tunneld（{TUNNELD_HOST}:{TUNNELD_PORT}），且未发现可用的 USB 设备。"
                    "请连接 iPhone，点击「一键启动 tunneld」（管理员权限），然后刷新设备状态。"
                ) from exc
            raise RuntimeError(_friendly_ios_error(exc)) from exc

        self._lockdown = lockdown
        self.connected_udid = getattr(lockdown, "udid", None) or self.requested_udid or "unknown"
        ver_str = str(getattr(lockdown, "product_version", "") or "")

        try:
            if ver_str and Version(ver_str) >= Version("17.0"):
                await self.close_without_clear()
                if tunneld_unreachable:
                    raise RuntimeError(
                        f"已检测到 USB 设备（iOS {ver_str}），但 iOS 17+ 必须通过 tunneld 隧道推送定位。"
                        "请先点击界面上的「一键启动 tunneld」或在管理员终端执行 "
                        "`pymobiledevice3 remote tunneld`。"
                    )
                raise RuntimeError(
                    f"tunneld 正在运行，但尚未为设备 {self.connected_udid}（iOS {ver_str}）建立隧道。"
                    "请解锁 iPhone、确认已开启开发者模式并重新插拔数据线后刷新。"
                )

            # iOS < 17: prefer persistent DvtProvider + LocationSimulation, fallback to DtSimulateLocation
            self.transport = "usb-lockdown-dvt"
            try:
                await self._open_dvt_location(lockdown, DvtProvider, LocationSimulation)
                return self.connected_udid
            except Exception:
                logger.info("Falling back to DtSimulateLocation on iOS %s", ver_str or "<17")
                try:
                    await auto_mount(lockdown)
                except Exception:
                    pass
                self.transport = "usb-lockdown-dt"
                self._dt_sim = DtSimulateLocation(lockdown)
                return self.connected_udid
        except RuntimeError:
            raise
        except Exception as exc:
            await self.close_without_clear()
            raise RuntimeError(_friendly_ios_error(exc)) from exc

    async def _open_dvt_location(
        self,
        service_provider: Any,
        dvt_cls: Any,
        loc_cls: Any,
    ) -> None:
        dvt = dvt_cls(service_provider)
        await dvt.__aenter__()
        try:
            loc_sim = loc_cls(dvt)
            await loc_sim.__aenter__()
        except Exception:
            with suppress(Exception):
                await dvt.__aexit__(None, None, None)
            raise
        self._dvt = dvt
        self._loc_sim = loc_sim

    async def set_location(self, wgs_lat: float, wgs_lon: float) -> None:
        """Push one WGS-84 coordinate over the persistent channel."""
        async with self._lock:
            if self._closed:
                raise RuntimeError("iOS 定位会话已关闭")
            if self._loc_sim is not None:
                await self._loc_sim.set(float(wgs_lat), float(wgs_lon))
                self._has_simulated = True
            elif self._dt_sim is not None:
                await self._dt_sim.set(float(wgs_lat), float(wgs_lon))
                self._has_simulated = True
            else:
                raise RuntimeError("iOS 定位通道未初始化")

    async def clear_location(self) -> bool:
        """Restore real GPS location on the connected iOS device."""
        async with self._lock:
            if self._closed:
                return False
            cleared = False
            if self._loc_sim is not None:
                await asyncio.wait_for(self._loc_sim.clear(), timeout=6.0)
                cleared = True
            elif self._dt_sim is not None:
                await asyncio.wait_for(self._dt_sim.clear(), timeout=6.0)
                cleared = True
            if cleared:
                self._has_simulated = False
            return cleared

    async def close_without_clear(self) -> None:
        """Close underlying DVT/RSD/lockdown transports safely."""
        async with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._loc_sim is not None:
                with suppress(Exception):
                    await asyncio.wait_for(self._loc_sim.__aexit__(None, None, None), timeout=3.0)
                self._loc_sim = None
            if self._dvt is not None:
                with suppress(Exception):
                    await asyncio.wait_for(self._dvt.__aexit__(None, None, None), timeout=3.0)
                self._dvt = None
            self._dt_sim = None
            if self._rsd is not None:
                with suppress(Exception):
                    await asyncio.wait_for(self._rsd.close(), timeout=3.0)
                self._rsd = None
            if self._lockdown is not None:
                with suppress(Exception):
                    await asyncio.wait_for(self._lockdown.close(), timeout=3.0)
                self._lockdown = None

    async def clear_and_close(self) -> bool:
        """Clear simulated GPS location and tear down all persistent connections."""
        cleared = False
        try:
            cleared = await self.clear_location()
        except Exception as exc:
            logger.warning("Failed to clear iOS location during teardown: %s", exc)
        finally:
            await self.close_without_clear()
        return cleared


class IOSDeviceService:
    """High-level device discovery, tunneld health check, and one-click recovery helper."""

    def __init__(self) -> None:
        self._active_session: Optional[IOSLocationSession] = None

    @property
    def active_session(self) -> Optional[IOSLocationSession]:
        return self._active_session

    def get_tunneld_command(self) -> str:
        py = sys.executable
        if platform.system() == "Windows":
            return f'"{py}" -m pymobiledevice3 remote tunneld'
        return f'sudo "{py}" -m pymobiledevice3 remote tunneld'

    async def open_session(self, udid: Optional[str] = None) -> IOSLocationSession:
        # Clean up any leftover session first
        if self._active_session is not None:
            await self._active_session.clear_and_close()
            self._active_session = None

        session = IOSLocationSession(udid=udid)
        await session.connect()
        self._active_session = session
        return session

    async def release_session(self, session: Optional[IOSLocationSession] = None) -> bool:
        target = session or self._active_session
        if target is None:
            return False
        cleared = await target.clear_and_close()
        if self._active_session is target:
            self._active_session = None
        return cleared

    async def clear_location_now(self, udid: Optional[str] = None) -> tuple[bool, str]:
        """Restore real GPS immediately (reusing active session if open, else opening a brief one)."""
        if self._active_session is not None and not self._active_session._closed:
            try:
                await self._active_session.clear_location()
                return True, f"已向当前连接设备（{self._active_session.connected_udid}）发送恢复真实定位指令"
            except Exception as exc:
                logger.warning("Clear on active session failed, retrying fresh session: %s", exc)

        temp_session = IOSLocationSession(udid=udid)
        try:
            dev_udid = await temp_session.connect()
            await temp_session.clear_location()
            return True, f"已成功恢复设备 {dev_udid} 的真实 GPS 定位"
        finally:
            await temp_session.close_without_clear()

    async def inspect_status(self) -> DeviceStatusResponse:
        """Probe tunneld and USB devices without holding persistent connections open."""
        from pymobiledevice3 import usbmux
        from pymobiledevice3.exceptions import TunneldConnectionError
        from pymobiledevice3.lockdown import create_using_usbmux
        from pymobiledevice3.tunneld.api import get_tunneld_device_by_udid, get_tunneld_tunnels

        tunneld_running = False
        tunneld_error: Optional[str] = None
        devices_by_udid: dict[str, DeviceInfo] = {}
        guidance: list[str] = []

        # 1. Probe tunneld HTTP API
        tunnels: dict[str, list[dict[str, Any]]] = {}
        try:
            tunnels = await asyncio.wait_for(get_tunneld_tunnels(TUNNELD_ADDRESS), timeout=2.5)
            tunneld_running = True
        except TunneldConnectionError:
            tunneld_running = False
            tunneld_error = f"未检测到运行中的 tunneld 服务（{TUNNELD_HOST}:{TUNNELD_PORT}）"
        except Exception as exc:
            tunneld_running = False
            tunneld_error = f"检测 tunneld 失败：{exc}"

        # Inspect each tunneled device (only if we don't already hold a session on it)
        for udid, tunnel_list in tunnels.items():
            info = DeviceInfo(
                udid=udid,
                name="iPhone (tunneld)",
                connection="tunneld",
                tunnel_ready=True,
                note=f"已就绪（{len(tunnel_list)} 条 RSD 隧道）",
            )
            if self._active_session and self._active_session.connected_udid == udid:
                info.note = "正在进行实时轨迹推送"
                devices_by_udid[udid] = info
                continue

            rsd = None
            try:
                rsd = await asyncio.wait_for(get_tunneld_device_by_udid(udid, TUNNELD_ADDRESS), timeout=4.0)
                if rsd is not None:
                    info.product_type = str(getattr(rsd, "product_type", "") or "")
                    info.product_version = str(getattr(rsd, "product_version", "") or "")
                    with suppress(Exception):
                        vals = getattr(rsd, "all_values", {}) or {}
                        if vals.get("DeviceName"):
                            info.name = str(vals["DeviceName"])
                    with suppress(Exception):
                        info.developer_mode = bool(await asyncio.wait_for(rsd.get_developer_mode_status(), timeout=2.0))
                        if info.developer_mode is False:
                            info.note = "隧道已通，但未开启开发者模式"
            except Exception as exc:
                info.note = f"隧道存在但读取详情受限：{type(exc).__name__}"
            finally:
                if rsd is not None:
                    with suppress(Exception):
                        await asyncio.wait_for(rsd.close(), timeout=2.0)
            devices_by_udid[udid] = info

        # 2. Also probe USB devices via usbmux so user sees plugged-in iPhones before tunneld starts
        try:
            mux_devices = await asyncio.wait_for(usbmux.list_devices(), timeout=1.5)
            for dev in mux_devices:
                udid = getattr(dev, "serial", "")
                if not udid or udid in devices_by_udid:
                    continue
                usb_info = DeviceInfo(
                    udid=udid,
                    name="iPhone (USB)",
                    connection="usb",
                    tunnel_ready=False,
                    note="已通过 USB 连接",
                )
                lockdown = None
                try:
                    lockdown = await asyncio.wait_for(create_using_usbmux(serial=udid, autopair=False), timeout=2.5)
                    vals = getattr(lockdown, "all_values", {}) or {}
                    usb_info.name = str(vals.get("DeviceName") or "iPhone")
                    usb_info.product_type = str(vals.get("ProductType") or "")
                    usb_info.product_version = str(vals.get("ProductVersion") or "")
                    with suppress(Exception):
                        usb_info.developer_mode = bool(
                            await asyncio.wait_for(lockdown.get_developer_mode_status(), timeout=1.5)
                        )
                    if usb_info.product_version and Version(usb_info.product_version) >= Version("17.0"):
                        usb_info.tunnel_ready = False
                        usb_info.note = (
                            "iOS 17+ 需要先启动 tunneld 隧道"
                            if not tunneld_running
                            else "等待 tunneld 建立隧道（请解锁并信任此电脑）"
                        )
                    else:
                        usb_info.tunnel_ready = True
                        usb_info.note = "iOS < 17，可直接通过 USB 推送定位"
                except Exception as exc:
                    usb_info.note = f"USB 已发现，请解锁并信任电脑（{type(exc).__name__}）"
                finally:
                    if lockdown is not None:
                        with suppress(Exception):
                            await asyncio.wait_for(lockdown.close(), timeout=1.5)
                devices_by_udid[udid] = usb_info
        except Exception as exc:
            logger.debug("usbmux device probe skipped: %s", exc)

        devices = list(devices_by_udid.values())
        if not tunneld_running:
            guidance.append("若使用 iOS 17 及以上系统，请点击「一键启动 tunneld」（需管理员权限），或使用「网页演练模式」无需手机直接测试。")
        elif not devices:
            guidance.append("tunneld 已运行，但暂未发现 iOS 设备：请用数据线连接 iPhone、解锁屏幕并点击「信任此电脑」，然后刷新状态。")
        else:
            for d in devices:
                if d.developer_mode is False:
                    guidance.append(f"设备 {d.name} 尚未开启开发者模式：设置 → 隐私与安全性 → 开发者模式。")

        return DeviceStatusResponse(
            tunneld_running=tunneld_running,
            tunneld_address=f"{TUNNELD_HOST}:{TUNNELD_PORT}",
            tunneld_error=tunneld_error,
            devices=devices,
            active_session_udid=self._active_session.connected_udid if self._active_session else None,
            platform=platform.system(),
            tunneld_command=self.get_tunneld_command(),
            guidance=guidance,
        )

    def launch_tunneld_elevated(self) -> tuple[bool, str]:
        """Trigger an elevated tunneld window on Windows (UAC), or return exact command on macOS/Linux."""
        sys_name = platform.system()
        cmd = self.get_tunneld_command()

        if sys_name == "Windows":
            py = sys.executable
            ps_script = (
                f"Start-Process -FilePath '{py}' "
                f"-ArgumentList '-m','pymobiledevice3','remote','tunneld','--host','{TUNNELD_HOST}','--port','{TUNNELD_PORT}' "
                f"-Verb RunAs"
            )
            try:
                subprocess.Popen(
                    ["powershell", "-NoProfile", "-Command", ps_script],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return (
                    True,
                    "已请求以管理员权限启动 tunneld，请在弹出的 Windows UAC 窗口中点击「是」，等待 3–5 秒后点击「刷新状态」。",
                )
            except Exception as exc:
                return False, f"自动提权启动失败（{exc}），请手动以管理员身份运行：{cmd}"

        return (
            False,
            f"当前系统（{sys_name}）需要在终端中输入密码提权，请复制执行：{cmd}",
        )
