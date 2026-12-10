# Codex 重装与还原（2026-12-10）

已重新安装并启用两个技能。**新开 Codex 线程后加载新版。**

| 技能 | 安装版本 | 源码快照提交 | 新缓存启动验收 |
| --- | --- | --- | --- |
| Look 只读排查 | `0.5.13+codex.local-20261210-152303` | Look 仓库 `a663040` | initialize、ping、45 个唯一工具通过 |
| Write 受控编辑 | `0.1.93+codex.local-20261210-reinstall` | Write 仓库 `4cb9375` | initialize、ping、32 个唯一工具通过 |

Write 最终动作专用包的 469 项运行资源校验通过，单动作和批量审批的目标 RefId 参数已从新缓存核对。`codex plugin list` 确认两者均为 installed、enabled。

## 出问题时恢复旧插件

本次备份目录：

```text
C:\Users\yuanchuan\AppData\Local\GxpLowcodeBackups\codex-reinstall-20261210-232230
```

在资源管理器中打开该目录，双击 `restore.cmd`，即可恢复本次重装前的两个插件；然后新开 Codex 线程。

也可以在 PowerShell 中选择只恢复一个：

```powershell
$backup = "$env:LOCALAPPDATA\GxpLowcodeBackups\codex-reinstall-20261210-232230"
& "$backup\restore.cmd" -Plugin look
# 只恢复 Write 时，把 look 改为 write；恢复两个时省略 -Plugin 参数。
```

恢复目标为 Look `0.5.11+codex.local-20261205-055015`、Write `0.1.91+codex.local-20261208-page-resolution`。脚本从旧安装缓存备份恢复市场包，再通过官方 Codex CLI 注册；恢复前会保留被替换的包。

回滚脚本的语法、参数、路径边界和备份身份检查通过；**尚未实际执行降级回滚**。

## 备份内容与 Git 定位

- `look/marketplace-plugin`、`write/marketplace-plugin`：重装前的市场包。
- `look/active-cache`、`write/active-cache`：重装前实际安装缓存的完整副本。
- `look-source.bundle`、`write-source.bundle`：含待安装源码快照及完整历史的 Git 备份，均已验证可用。
- `backup.json`：原始路径、旧版本和源码提交。
- `look-install.log`、`write-install.json`、`plugins-after.txt`：安装与验收记录。

Git 标签：

| 仓库 | 重装前原 HEAD | 本次安装源码 |
| --- | --- | --- |
| Look | `backup/codex-before-reinstall-20261210` | `backup/codex-install-source-20261210` |
| Write | `backup/write-before-codex-reinstall-20261210` | `backup/write-codex-source-20261210` |

插件恢复用上面的脚本；要查看源码旧版本，可通过这些标签定位。

## CPM 命令已修复

原 `cpm.cmd` 指向 pytest 临时测试解释器，无法运行。已通过 Look 正式安装器重新建立命令，`cpm --version` 和 `cpm status` 的 CLI 均为 `0.3.3`。

当前 CPM 快照状态为过期，状态记录有 1 次既往刷新失败；需要最新页面数据时按正常流程刷新。插件回滚保留修复后的 CPM 命令，不恢复有故障的旧入口。
