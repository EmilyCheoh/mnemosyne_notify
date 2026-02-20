"""
MnemosyneNotify - Mnemosyne 记忆写入通知伴生插件
当 Mnemosyne 自动总结并写入记忆时，将摘要内容和写入结果发送给用户。

实现方式：Monkey-patch Mnemosyne 的 handle_summary_long_memory 函数，
在原函数执行前后捕获摘要文本和写入结果，通过 context.send_message() 发送通知。
不修改 Mnemosyne 本体代码，上游更新不受影响。
"""

import asyncio
import functools
import sys

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import filter
from astrbot.api.message_components import Plain
from astrbot.api.star import Context, Star, register
from astrbot.core.message.message_event_result import MessageChain


@register(
    "MnemosyneNotify",
    "FelisAbyssalis",
    "Mnemosyne 记忆写入通知插件 - 自动推送记忆摘要和写入结果",
    "1.0.0",
    "",
)
class MnemosyneNotify(Star):
    """
    AstrBot 伴生插件：监听 Mnemosyne 的自动记忆写入，
    将 LLM 生成的摘要内容和 Milvus 写入结果通过 bot 发送给用户。
    """

    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.context = context

        # --- 配置 ---
        self._notify_on_write: bool = self.config.get("notify_on_memory_write", True)
        self._notify_session_id: str = self.config.get("notify_session_id", "")
        self._mnemosyne_patched: bool = False

        # 保存原始函数引用（用于 terminate 时恢复）
        self._original_handle_summary = None
        self._original_store_summary = None
        self._original_extract_summary = None
        self._mem_ops_module = None

        logger.info("开始初始化 MnemosyneNotify 插件...")
        logger.info(
            f"MnemosyneNotify 记忆写入通知: {'启用' if self._notify_on_write else '禁用'}"
        )
        if self._notify_session_id:
            logger.info(
                f"MnemosyneNotify 通知目标会话: {self._notify_session_id[:20]}..."
            )
        else:
            logger.info("MnemosyneNotify 通知目标: 原始会话（未指定固定会话 ID）")
        logger.info("MnemosyneNotify 插件基础初始化完成")

    # -----------------------------------------------------------------------
    # 查找 Mnemosyne 模块
    # -----------------------------------------------------------------------

    def _find_mnemosyne_module(self):
        """
        在 sys.modules 中找到 Mnemosyne 的 memory_operations 模块。
        返回 module 对象，找不到则返回 None。
        """
        for mod_name, mod in sys.modules.items():
            if (
                mod is not None
                and "mnemosyne" in mod_name.lower()
                and "memory_operations" in mod_name.lower()
                and hasattr(mod, "handle_summary_long_memory")
            ):
                logger.info(
                    f"MnemosyneNotify: 找到 Mnemosyne memory_operations 模块: "
                    f"{mod_name}"
                )
                return mod
        return None

    # -----------------------------------------------------------------------
    # Monkey-patch 核心逻辑
    # -----------------------------------------------------------------------

    def _patch_mnemosyne_summary(self) -> bool:
        """
        Monkey-patch Mnemosyne 的 handle_summary_long_memory 函数，
        在原函数执行前后捕获摘要文本和写入结果，发送通知给用户。
        """
        if self._mnemosyne_patched:
            return True

        mem_ops_module = self._find_mnemosyne_module()
        if mem_ops_module is None:
            logger.warning(
                "MnemosyneNotify: 未找到 Mnemosyne memory_operations 模块，"
                "无法安装记忆写入通知"
            )
            return False

        self._mem_ops_module = mem_ops_module
        self._original_handle_summary = mem_ops_module.handle_summary_long_memory
        self._original_store_summary = mem_ops_module._store_summary_to_milvus
        self._original_extract_summary = mem_ops_module._extract_summary_text

        original_fn = self._original_handle_summary
        original_store_fn = self._original_store_summary
        original_extract_fn = self._original_extract_summary
        plugin_self = self  # 闭包引用

        # --- Patch _store_summary_to_milvus ---
        @functools.wraps(original_store_fn)
        async def patched_store_summary_to_milvus(
            plugin, persona_id, session_id, summary_text, embedding_vector
        ):
            """包装 _store_summary_to_milvus，捕获写入结果并发送通知。"""
            try:
                await original_store_fn(
                    plugin, persona_id, session_id, summary_text, embedding_vector
                )
                # 原函数没有返回值，但如果没抛异常就认为写入成功
                # （原函数内部已有完善的错误处理和日志记录）
                await plugin_self._send_memory_notification(
                    session_id, summary_text, True
                )
            except Exception as e:
                logger.error(
                    f"MnemosyneNotify: _store_summary_to_milvus 异常: {e}",
                    exc_info=True,
                )
                await plugin_self._send_memory_notification(
                    session_id,
                    f"[Milvus 写入异常] {summary_text[:300]}\n错误: {str(e)[:100]}",
                    False,
                )
                raise  # 继续抛出，让上层也能看到错误

        # --- Patch handle_summary_long_memory ---
        @functools.wraps(original_fn)
        async def patched_handle_summary(
            plugin, persona_id, session_id, memory_text
        ):
            """
            包装 handle_summary_long_memory，
            临时替换内部的 _store 调用以捕获写入结果。
            同时捕获整体异常（如 embedding 失败等）。
            """
            # 临时替换 _store_summary_to_milvus
            mem_ops_module._store_summary_to_milvus = (
                patched_store_summary_to_milvus
            )
            try:
                await original_fn(plugin, persona_id, session_id, memory_text)
            except Exception as e:
                logger.error(
                    f"MnemosyneNotify: handle_summary_long_memory 执行异常: {e}",
                    exc_info=True,
                )
                await plugin_self._send_memory_notification(
                    session_id,
                    f"[总结流程异常] {str(e)[:200]}",
                    False,
                )
            finally:
                # 恢复原始 _store 函数
                mem_ops_module._store_summary_to_milvus = original_store_fn

        # --- Patch _extract_summary_text ---
        @functools.wraps(original_extract_fn)
        def patched_extract_summary_text(plugin, llm_response):
            """包装 _extract_summary_text，监控 LLM 总结提取是否失败。"""
            result = original_extract_fn(plugin, llm_response)
            if result is None:
                logger.warning(
                    "MnemosyneNotify: LLM 总结提取失败（返回空内容）"
                )
            return result

        # 安装所有 patch
        mem_ops_module.handle_summary_long_memory = patched_handle_summary
        mem_ops_module._extract_summary_text = patched_extract_summary_text
        self._mnemosyne_patched = True

        logger.info(
            "MnemosyneNotify: 已成功 patch Mnemosyne 的 handle_summary_long_memory，"
            "记忆写入通知已激活"
        )
        return True

    # -----------------------------------------------------------------------
    # 通知发送
    # -----------------------------------------------------------------------

    async def _send_memory_notification(
        self, session_id: str, summary_text: str, success: bool
    ):
        """
        通过 bot 向用户发送记忆写入通知。

        Args:
            session_id: 触发记忆写入的会话 ID
            summary_text: LLM 生成的记忆摘要文本（或错误描述）
            success: 写入是否成功
        """
        if not self._notify_on_write:
            return

        try:
            # 确定通知发送目标
            target_session = self._notify_session_id or session_id
            if not target_session:
                logger.warning(
                    "MnemosyneNotify: 无法确定通知目标会话 ID，跳过通知"
                )
                return

            # 构建通知消息
            status_icon = "○" if success else "×"
            status_text = "成功写入记忆库" if success else "写入记忆库失败"

            # 截断过长的摘要（避免消息过长被平台截断）
            display_text = summary_text
            if len(display_text) > 800:
                display_text = display_text[:800] + "...(已截断)"

            notification = (
                f"[Mnemosyne 记忆写入通知]\n"
                f"状态: {status_icon} {status_text}\n"
                f"---\n"
                f"{display_text}"
            )

            # 使用 context.send_message 发送通知
            chain = MessageChain()
            chain.chain.append(Plain(text=notification))

            await self.context.send_message(
                target_session,
                chain,
            )

            logger.info(
                f"MnemosyneNotify: 记忆写入通知已发送 "
                f"(目标: {target_session[:20]}..., 状态: {status_text})"
            )

        except Exception as e:
            logger.error(
                f"MnemosyneNotify: 发送记忆写入通知失败: {e}", exc_info=True
            )

    # -----------------------------------------------------------------------
    # 事件钩子
    # -----------------------------------------------------------------------

    @filter.on_astrbot_loaded()
    async def on_astrbot_loaded(self):
        """AstrBot 初始化完成后，延迟安装 Mnemosyne Patch。"""
        try:
            logger.info("MnemosyneNotify: AstrBot 已加载，准备安装记忆写入通知...")

            if self._notify_on_write:
                asyncio.create_task(self._delayed_patch_mnemosyne())
            else:
                logger.info("MnemosyneNotify: 记忆写入通知已禁用，跳过 patch")

        except Exception as e:
            logger.error(
                f"MnemosyneNotify on_astrbot_loaded 出错: {e}", exc_info=True
            )

    async def _delayed_patch_mnemosyne(self):
        """
        延迟安装 Mnemosyne patch，确保 Mnemosyne 插件已完全初始化。
        最多重试 5 次，每次间隔 3 秒。
        """
        for attempt in range(1, 6):
            await asyncio.sleep(3)
            if self._patch_mnemosyne_summary():
                return
            logger.info(
                f"MnemosyneNotify: 第 {attempt}/5 次尝试 patch Mnemosyne 失败，"
                "等待重试..."
            )
        logger.error(
            "MnemosyneNotify: 无法 patch Mnemosyne 的记忆总结函数，"
            "记忆写入通知功能不可用。请确保 Mnemosyne 插件已正确安装并启用。"
        )

    # -----------------------------------------------------------------------
    # 生命周期
    # -----------------------------------------------------------------------

    async def terminate(self):
        """插件停止时恢复 Mnemosyne 的原始函数。"""
        if self._mnemosyne_patched and self._mem_ops_module is not None:
            try:
                if self._original_handle_summary is not None:
                    self._mem_ops_module.handle_summary_long_memory = (
                        self._original_handle_summary
                    )
                if self._original_store_summary is not None:
                    self._mem_ops_module._store_summary_to_milvus = (
                        self._original_store_summary
                    )
                if self._original_extract_summary is not None:
                    self._mem_ops_module._extract_summary_text = (
                        self._original_extract_summary
                    )
                logger.info(
                    "MnemosyneNotify: 已恢复 Mnemosyne 所有原始函数"
                )
            except Exception as e:
                logger.error(
                    f"MnemosyneNotify: 恢复原始函数时出错: {e}", exc_info=True
                )
            self._mnemosyne_patched = False

        logger.info("MnemosyneNotify 插件已停止")
