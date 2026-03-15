# coding: utf-8
"""
快捷键管理器（重构版-Linux适配）
最小修改：移除Windows win32_event_filter，改用Linux原生on_press监听
实现：按下开启录音 / 再按下关闭录音
"""
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Dict, List, Optional

from pynput import keyboard, mouse

from . import logger
# 移除Windows专属的KeyMapper（Linux无用）
from util.client.shortcut.emulator import ShortcutEmulator
from util.client.shortcut.event_handler import ShortcutEventHandler
from util.client.shortcut.task import ShortcutTask

if TYPE_CHECKING:
    from util.client.shortcut.shortcut_config import Shortcut
    from util.client.state import ClientState


class ShortcutManager:
    """
    快捷键管理器（Linux原生监听版）
    移除Windows win32_event_filter，改用on_press原生监听，按下切换录音
    """

    def __init__(self, state: 'ClientState', shortcuts: List['Shortcut']):
        self.state = state
        self.shortcuts = shortcuts

        self.keyboard_listener: Optional[keyboard.Listener] = None
        self.mouse_listener: Optional[mouse.Listener] = None
        self.tasks: Dict[str, ShortcutTask] = {}
        self._pool = ThreadPoolExecutor(max_workers=4)
        self._emulator = ShortcutEmulator()
        self._restoring_keys = set()
        self._event_handler = ShortcutEventHandler(self.tasks, self._pool, self._emulator)

        self._init_tasks()
        # 核心1：录音状态标记（按下切换）
        self._is_recording = False
        # 核心2：获取配置的快捷键（如f1），转为pynput识别的格式
        self._target_key = self._get_pynput_key(next(iter(self.tasks.keys())) if self.tasks else 'f1')
        # 新增：防抖标记，防止短按重复触发
        self._key_pressed = False

    def _init_tasks(self) -> None:
        """初始化所有快捷键任务（官方原版逻辑）"""
        from config_client import ClientConfig as Config
        for shortcut in self.shortcuts:
            if not shortcut.enabled:
                continue
            task = ShortcutTask(shortcut, self.state)
            task._manager_ref = lambda: self
            task.pool = self._pool
            task.threshold = shortcut.get_threshold(Config.threshold)
            self.tasks[shortcut.key] = task

    def _get_pynput_key(self, key_name: str) -> keyboard.Key:
        """将按键名（如f1）转为pynput.Key对象（Linux原生识别）"""
        try:
            return getattr(keyboard.Key, key_name.lower())
        except AttributeError:
            logger.warning(f"按键{key_name}不支持，默认使用f1")
            return keyboard.Key.f1

    def _on_key_press(self, key):
        """按键按下回调：开始录音"""
        # 只响应目标按键（如 f1）且必须是第一次按下（防抖，防止系统自动重复按键消息）
        if key == self._target_key and not self._is_recording:
            task = next(iter(self.tasks.values())) if self.tasks else None
            if not task:
                logger.error("未找到可用的录音任务")
                return True

            # 长按逻辑：按下即启动
            task.launch()
            self._is_recording = True
            logger.info(f"[{self._target_key.name if hasattr(self._target_key, 'name') else self._target_key}] 长按中 - 正在录音... 🎙️")
        
        return True

    def _on_key_release(self, key):
        """按键松开回调：停止录音"""
        # 当目标按键松开，且当前正在录音状态时，触发停止
        if key == self._target_key and self._is_recording:
            task = next(iter(self.tasks.values())) if self.tasks else None
            if task:
                task.finish()
                logger.info(f"[{self._target_key.name if hasattr(self._target_key, 'name') else self._target_key}] 已松开 - 停止录音 ✅")
            
            # 重置状态
            self._is_recording = False
            self._key_pressed = False # 兼容你之前的变量名
            
        return True

    # ========== 移除所有Windows专属的win32_event_filter相关代码 ==========
    def create_keyboard_filter(self):
        """兼容官方方法，Linux下无实际作用"""
        def win32_event_filter(msg, data):
            return True
        return win32_event_filter

    def create_mouse_filter(self):
        """兼容官方方法，Linux下禁用鼠标监听"""
        def win32_event_filter(msg, data):
            return True
        return win32_event_filter

    def _handle_mouse_keyup(self, button_name: str, task) -> None:
        """兼容官方方法，Linux下禁用"""
        return

    # ========== 按键恢复/防自捕获（官方原版逻辑，未修改） ==========
    def schedule_restore(self, key: str) -> None:
        from pynput import keyboard
        self._restoring_keys.add(key)
        def do_restore():
            time.sleep(0.05)
            if key == 'caps_lock':
                controller = keyboard.Controller()
                controller.press(keyboard.Key.caps_lock)
                controller.release(keyboard.Key.caps_lock)
        self._pool.submit(do_restore)

    def is_restoring(self, key: str) -> bool:
        return key in self._restoring_keys

    def clear_restoring_flag(self, key: str) -> None:
        self._restoring_keys.discard(key)

    def _check_emulating(self, key_name: str, msg: int, is_mouse: bool = False) -> bool:
        if not self._emulator.is_emulating(key_name):
            return False
        if is_mouse:
            if msg == 0:
                self._emulator.clear_emulating_flag(key_name)
        else:
            if msg in (0, 1):
                self._emulator.clear_emulating_flag(key_name)
        return True

    def _check_restoring(self, key_name: str, msg: int) -> bool:
        if not self.is_restoring(key_name):
            return False
        if msg in (0, 1):
            self.clear_restoring_flag(key_name)
        return True

    # ========== 启动/停止（核心修改：取消suppress，恢复on_release） ==========
    def start(self) -> None:
        """启动Linux原生键盘监听，禁用鼠标监听，取消全局阻塞"""
        has_keyboard = any(s.type == 'keyboard' for s in self.shortcuts if s.enabled)
        has_mouse = any(s.type == 'mouse' for s in self.shortcuts if s.enabled)

        # Linux原生键盘监听：取消suppress，恢复on_release，仅拦截目标按键
        if has_keyboard:
            self.keyboard_listener = keyboard.Listener(
                on_press=self._on_key_press,  # 按下回调
                on_release=self._on_key_release,  # 恢复松开回调
                # 移除suppress=True，取消全局键盘阻塞
            )
            self.keyboard_listener.start()
            logger.info("键盘监听器已启动（Linux原生版，按下切换录音，不阻塞其他按键）")

        # Linux下禁用鼠标监听
        if has_mouse:
            logger.warning("Linux下禁用鼠标快捷键监听")

        # 打印快捷键信息
        for shortcut in self.shortcuts:
            if shortcut.enabled:
                logger.info(f"  [{shortcut.key}] 按下切换模式, 阻塞:{shortcut.suppress}, 普通键")

    def stop(self) -> None:
        """停止监听+强制停止录音（官方原版+状态重置）"""
        if self.keyboard_listener:
            self.keyboard_listener.stop()
            logger.debug("键盘监听器已停止")
        if self.mouse_listener:
            self.mouse_listener.stop()
            logger.debug("鼠标监听器已停止")

        # 强制停止录音并重置所有状态
        for task in self.tasks.values():
            if task.is_recording or self._is_recording:
                task.cancel()
                self._is_recording = False
                logger.info("客户端退出，强制停止录音 ✅")
        # 重置防抖标记
        self._key_pressed = False

        self._pool.shutdown(wait=False)
        logger.debug("快捷键管理器线程池已关闭")
