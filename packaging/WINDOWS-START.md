# budget-tool Windows 使用说明

1. 解压整个目录，保留 `budget-tool.exe` 和 `_internal`，不要只复制 exe。
2. 双击或从终端运行 `budget-tool.exe`。
3. 常用命令：

```powershell
.\budget-tool.exe report --config .\config.yml --month 2025-11
.\budget-tool.exe issues --config .\config.yml --month 2025-12
.\budget-tool.exe tui --config .\config.yml --month 2025-11
```

TUI 需要 Windows Terminal 或支持现代终端能力的控制台。配置和账本仍然在外部编辑，保存后 TUI 会自动重算。
