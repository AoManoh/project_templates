# 编码与字符安全细则（`GATE-ENCODING` 扩展片段）

- 所有文本文件必须使用 **UTF-8 无 BOM** 编码；禁止转换为 GBK、ANSI、Windows-1252 或 Latin-1。
- 修改文件时必须保持原始合法 UTF-8 字符完整，不得破坏多语言字符或特殊符号；编码不确定时先用脚本检测字节序列，可能产生乱码时立即停止并提示用户。
- 优先使用结构化文件编辑工具按精确片段替换，避免对整份含中文的大文件做编码敏感的终端管道覆写。
- **严禁按字节截断多字节文本**：在 Linux / WSL Shell 中禁止对含中文的文本使用 `cut -c`（`cut` 在部分 locale 下按字节切分，会把 3 字节 UTF-8 汉字截成残缺字节序列，破坏文件合法性）；截断长行统一使用 Python 按字符切片。
- **Windows / PowerShell 安全读写**：在原生 PowerShell（尤其 Windows PowerShell 5.1）中整体写入或合并含中文的文件时，必须显式调用无 BOM 的 .NET API：
  - 写入：`[System.IO.File]::WriteAllText($path, $text, (New-Object System.Text.UTF8Encoding $false))`
  - 读取：`[System.IO.File]::ReadAllText($path, (New-Object System.Text.UTF8Encoding $false))`
  - **禁用** `Get-Content | Set-Content -Encoding UTF8` 或重定向 `>` 转存中文文件（PowerShell 5.1 默认按系统活动代码页 GBK 读入并写出带 BOM 的 UTF-8，会导致不可逆的双重转码乱码）。
- 仓库根目录通过 `.gitattributes` 将规则、技能定义与脚本文件固定为 `text eol=lf`，跨 Windows 与 Linux / WSL 协作对比差异时可配合 `git diff --ignore-cr-at-eol` 排除行尾符干扰。
