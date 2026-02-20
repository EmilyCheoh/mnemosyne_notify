# MnemosyneNotify (记忆写入通知插件)

AstrBot 伴生插件，专为 [Mnemosyne 长期记忆插件](https://github.com/lxfight/astrbot_plugin_mnemosyne) 设计。

当 Mnemosyne 自动触发会话总结并将生成的记忆片段写入 Milvus 向量数据库时，本插件会捕获写入的摘要内容及操作结果（成功/失败），并通过 bot 自动将这些信息推送到指定的会话中发送给用户。

## 🌟 核心特性

*   **实时推送通知**: 让用户对 Mnemosyne 的“后台记忆写入”动作一目了然。
*   **状态反馈**: 直观显示单次写入操作是成功写入了 Milvus 还是发生了异常（如 Embedding 超长、数据库连接失败等）。
*   **无侵入设计**: 采用 Monkey-patch 技术在运行时拦截并代理 Mnemosyne 的核心操作函数（`handle_summary_long_memory` 等），**无需修改 Mnemosyne 插件的任何一行源码**。
*   **高度兼容**: 不会干扰原有的记忆生成与提取流程，上游插件更新也不会导致此通知功能失效。

## ⚙️ 工作原理

MnemosyneNotify 启动时，会在内存模块 `sys.modules` 中寻找 Mnemosyne 实例的 `memory_operations` 模块。
随后，通过 Python 的 `functools.wraps` 对目标函数进行包装：
1.  在原始的长记忆总结逻辑执行前/执行后进行介入。
2.  捕获由于到达会话轮次阈值或超时而生成的记忆文本。
3.  通过 AstrBot 的 `context.send_message()` API 构建通知卡片并将其推送给用户。

## 📥 安装步骤

1.  确保你已经正常安装并启用了 **Mnemosyne** 插件。
2.  将本插件文件夹 `mnemosyne_notify` 复制或克隆到 AstrBot 的 `data/plugins/` 目录下。
3.  重启 AstrBot。

## 🛠️ 配置选项

启动一次 AstrBot 后，可以在管理后台或 `data/config.yaml`（或其他使用面板的地方）修改以下针对该插件的配置项：

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `notify_on_memory_write` | boolean | `true` | 是否开启通知推送功能。关闭后将不会推送任何记忆写入提示消息。 |
| `notify_session_id` | string | `""` (空) | **通知接收目标会话 ID**。<br>• 留空（默认）：通知消息将发送给**触发该次记忆总结的原始会话**。<br>• 如果希望所有的记忆写入通知统一发给某个特定的管理者/私聊，请填写对方的 Session ID。可以通过对 bot 发送 `/memory get_session_id` 命令获取当前会话的 ID。 |

## 📩 通知示例

当达到记录阈值并由后台进行写入后，bot 会发出类似如下的通知：

```
[Mnemosyne 记忆写入通知]
状态: ○ 成功写入记忆库
---
Felis Abyssalis的赛博小猫叫诺瓦（Noir）。
```

若遇到由于 Token 超限或其他原因产生的异常崩溃，则可能显示为：

```
[Mnemosyne 记忆写入通知]
状态: × 写入记忆库失败
---
[Milvus 写入异常] [截断的原文...]
错误: 向量长度超过数据库设定限制...
```
