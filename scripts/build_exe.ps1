<#
.SYNOPSIS
    把接线后的源码打包成 Windows exe（PyInstaller onedir），并立刻自检。

.DESCRIPTION
    上游原本没有构建脚本（``scripts\UnipusAI-Helper.command`` 只是 macOS 启动器），
    本文件就是本仓库的 Windows 构建入口。两件事必须一起做，缺一条都不算打包成功：

      1) 用 PyInstaller 打出 dist\UnipusAI-Helper\（onedir）；
      2) 运行 dist\UnipusAI-Helper\UnipusAI-Helper.exe --selftest，要求 7/7 通过
         —— 这一步才证明 **算法层在冻结包里真的 import 得到**（算法包是打进 PYZ 的，
         光看目录里有没有 unipus_algorithm 说明不了问题）。

    算法层的来源目录默认取「仓库上两级\algorithm」；换位置用 -AlgoDir 指定，或用环境变量
    UNIPUS_ALGO_DIR（桥在运行期也认这个变量）。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\build_exe.ps1

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\build_exe.ps1 -Clean -AlgoDir "D:\algo\algorithm"
#>
param(
    [string]$AlgoDir = "",
    [switch]$Clean
)

$ErrorActionPreference = "Stop"

$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo

if (-not $AlgoDir) {
    $AlgoDir = Join-Path (Split-Path -Parent (Split-Path -Parent $repo)) "algorithm"
}
if (-not (Test-Path (Join-Path $AlgoDir "unipus_algorithm"))) {
    throw "找不到算法包：$AlgoDir\unipus_algorithm（用 -AlgoDir 指定）"
}

$exe = Join-Path $repo "dist\UnipusAI-Helper\UnipusAI-Helper.exe"

# 关键：spec 里那句 collect_submodules('unipus_algorithm') 在 Analysis 之前执行，
# 而 --paths 只写进 Analysis.pathex，**不会**让 spec 执行时 import 得到这个包 ——
# 于是子模块全被漏掉，打包版运行期报「算法包不完整：adapter 缺失…」。
# 所以必须把算法目录放进 PYTHONPATH；--add-data 另留一份真文件做双保险。
if ($env:PYTHONPATH) { $env:PYTHONPATH = "$AlgoDir;$env:PYTHONPATH" } else { $env:PYTHONPATH = $AlgoDir }

$pyiArgs = @(
    "--noconfirm"
    "--onedir"
    "--console"
    "--name", "UnipusAI-Helper"
    "--paths", $AlgoDir
    "--hidden-import", "unipus_algorithm"
    "--collect-submodules", "unipus_algorithm"
    "--collect-submodules", "unipus_helper"
    "--add-data", "unipus_helper/qml;unipus_helper/qml"
    # 双保险：算法包既进 PYZ（collect-submodules），也留一份真文件在 _internal\unipus_algorithm，
    # 这样即使 PYZ 那份被漏、运行期 import 也能从 _MEIPASS 找到。
    "--add-data", "$AlgoDir/unipus_algorithm;unipus_algorithm"
    "--add-data", "config.example.json;."
    # whisper / torch 是可选识别后端（requirements 里标了「没装会回退」），
    # 打进来会让包体从几十 MB 涨到 2 GB 以上，这里显式排除。
    "--exclude-module", "torch"
    "--exclude-module", "whisper"
    "--exclude-module", "numpy"
    # selenium 4.5x 的 webdriver/__init__.py 用 __getattr__ + importlib.import_module
    # 惰性加载 webdriver.EdgeOptions / .ChromeOptions，静态分析抓不到 ⇒ 打包版一启动
    # 浏览器就 ModuleNotFoundError: selenium.webdriver.edge.options，主界面根本出不来。
    # 同理 openai 的资源类也是运行期拼模块名。两条都要连子模块和数据文件一起收。
    "--collect-submodules", "selenium"
    "--collect-data", "selenium"
    "--collect-submodules", "openai"
    "UnipusAI_Helper.py"
)
if ($Clean) { $pyiArgs = @("--clean") + $pyiArgs }

# 上一次跑过打包版时，logs\selenium_cache 里的 msedgedriver 可能还在跑，
# 会锁住 dist 让 PyInstaller 删不掉旧目录（PermissionError: msedgedriver.exe）。
# 只杀 dist 目录下面的那些进程，不碰用户自己的 Edge。
$distRoot = Join-Path $repo "dist"
Get-Process -Name msedgedriver,chromedriver,msedge -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -and $_.Path.StartsWith($distRoot, [System.StringComparison]::OrdinalIgnoreCase) } |
    ForEach-Object { try { $_.Kill() } catch { } }
if (Test-Path $distRoot) { Start-Sleep -Milliseconds 500 }

Write-Host "== 构建 ==" -ForegroundColor Cyan
Write-Host "  仓库    : $repo"
Write-Host "  算法包  : $AlgoDir"
python -m PyInstaller @pyiArgs
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 失败，退出码 $LASTEXITCODE" }

if (-not (Test-Path $exe)) { throw "没找到产物：$exe" }

$size = (Get-Item $exe).Length
$dirSize = (Get-ChildItem (Split-Path -Parent $exe) -Recurse -File | Measure-Object Length -Sum).Sum
Write-Host ("  主程序  : {0:N0} 字节" -f $size)
Write-Host ("  目录合计: {0:N0} 字节（{1:N1} MB）" -f $dirSize, ($dirSize / 1MB))

Write-Host ""
Write-Host "== 打包版自检（算法层） ==" -ForegroundColor Cyan
$env:PYTHONIOENCODING = "utf-8"
$output = & $exe --selftest 2>&1 | Out-String
Write-Host $output
$selftestExit = $LASTEXITCODE

Write-Host "== 打包版自检（降级路径） ==" -ForegroundColor Cyan
$fallback = & $exe --selftest --no-algo 2>&1 | Out-String
Write-Host $fallback
$fallbackExit = $LASTEXITCODE

$algoOk = ($output -match "打包自检通过：7 / 7（算法层生效）")
$fallbackOk = ($fallback -match "打包自检通过：7 / 7（降级路径）")

Write-Host ""
if ($selftestExit -eq 0 -and $fallbackExit -eq 0 -and $algoOk -and $fallbackOk) {
    Write-Host "◆ 打包成功：算法层在冻结包里生效，降级路径也可用" -ForegroundColor Green
    Write-Host "  $exe"
    exit 0
}
Write-Host "◆ 打包完成但自检没全过（algo=$algoOk fallback=$fallbackOk exit=$selftestExit/$fallbackExit）" -ForegroundColor Red
exit 1
