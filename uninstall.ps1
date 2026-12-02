# 로컬 AI 비서 삭제 스크립트
# 항목마다 지울지 물어봐요. 그냥 Enter를 누르면 '아니요'예요 (안전한 쪽).
#
# 사용법: uninstall.bat 더블클릭
# 연습 모드(아무것도 지우지 않고 무엇을 할지만 보여줌): uninstall.bat -DryRun

param(
    [switch]$DryRun,        # 실제로 지우지 않고 무엇을 할지만 보여준다
    [string]$AutoAnswer = "" # 테스트용: 모든 질문에 이 답을 넣는다 (예: y). 평소엔 쓰지 않는다
)

$ErrorActionPreference = "Stop"
$AppDir     = $PSScriptRoot
$DataDir    = Join-Path $env:APPDATA "LocalAssistant"
$OllamaDir  = Join-Path $env:USERPROFILE ".ollama"
$OllamaExe  = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"
$OllamaLogs = Join-Path $env:LOCALAPPDATA "Ollama"
$WhisperDir = Join-Path $env:USERPROFILE ".cache\huggingface\hub\models--Systran--faster-whisper-small"
$AppModels  = @("qwen3:4b-instruct", "qwen3:4b")   # 이 앱이 내려받은 대화 모델
$Done = New-Object System.Collections.Generic.List[string]
$Kept = New-Object System.Collections.Generic.List[string]

function Ask([string]$question) {
    if ($AutoAnswer) { Write-Host "$question (y/N) $AutoAnswer"; $a = $AutoAnswer }
    else { $a = Read-Host "$question (y/N)" }
    return ($a.Trim() -match '^(y|yes|ㅛ|네|예|응)$')
}

function SizeText([string]$path) {
    if (-not (Test-Path $path)) { return "없음" }
    $bytes = (Get-ChildItem $path -Recurse -File -Force -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum
    if ($bytes -ge 1GB) { return "{0:N1}GB" -f ($bytes / 1GB) }
    if ($bytes -ge 1MB) { return "{0:N0}MB" -f ($bytes / 1MB) }
    return "{0:N0}KB" -f ([math]::Max(1, $bytes / 1KB))
}

function Remove-Path([string]$path, [string]$label) {
    if (-not (Test-Path $path)) { return }
    if ($DryRun) { Write-Host "  [연습] 지울 예정: $path" -ForegroundColor DarkYellow }
    else { Remove-Item $path -Recurse -Force; Write-Host "  지웠어요: $path" -ForegroundColor Green }
    $Done.Add($label)
}

function Step([string]$title) { Write-Host ""; Write-Host "■ $title" -ForegroundColor Cyan }

Write-Host "=========================================" -ForegroundColor Cyan
Write-Host "  로컬 AI 비서 삭제" -ForegroundColor Cyan
if ($DryRun) { Write-Host "  (연습 모드: 실제로는 아무것도 지우지 않아요)" -ForegroundColor DarkYellow }
Write-Host "=========================================" -ForegroundColor Cyan
Write-Host "항목마다 지울지 물어볼게요. 그냥 Enter를 누르면 지우지 않아요."

# ---------------------------------------------------------------- 0. 실행 중인 앱 닫기
# 앱은 이 폴더의 .venv 파이썬으로 실행되고, 그 파이썬이 실제 파이썬을 하나 더 띄운다 (둘 다 찾는다)
$py = @(Get-CimInstance Win32_Process -Filter "Name like 'python%'" -ErrorAction SilentlyContinue)
$launchers = @($py | Where-Object { $_.ExecutablePath -and $_.ExecutablePath -like "$AppDir\*" })
$launcherIds = @($launchers | ForEach-Object { $_.ProcessId })
$running = @($launchers) + @($py | Where-Object { $launcherIds -contains $_.ParentProcessId })
if ($running.Count -gt 0) {
    Step "앱이 아직 켜져 있어요"
    if (Ask "앱을 닫을까요? (닫아야 데이터를 지울 수 있어요)") {
        if ($DryRun) { Write-Host "  [연습] 앱 프로세스 $($running.Count)개를 닫을 예정" -ForegroundColor DarkYellow }
        else { $running | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; Start-Sleep -Seconds 1 }
    } else {
        Write-Host "  앱이 켜져 있으면 일부 파일을 지우지 못할 수 있어요." -ForegroundColor Yellow
    }
}

# ---------------------------------------------------------------- 1. 내 데이터
Step "1. 대화·기억·캘린더·설정  ($DataDir, $(SizeText $DataDir))"
if (Test-Path $DataDir) {
    Write-Host "  대화 기록, 나에 대한 기억, 일정·할 일, 설정이 모두 여기 있어요. 지우면 되돌릴 수 없어요."
    if (Ask "  지울까요?") {
        $db = Join-Path $DataDir "data.db"
        if ((Test-Path $db) -and (Ask "  지우기 전에 바탕화면에 백업해 둘까요? (추천)")) {
            $desktop = [Environment]::GetFolderPath("Desktop")
            $backup = Join-Path $desktop ("로컬AI비서-백업-" + (Get-Date -Format "yyyyMMdd-HHmm") + ".db")
            if ($DryRun) { Write-Host "  [연습] 백업 예정: $backup" -ForegroundColor DarkYellow }
            else { Copy-Item $db $backup; Write-Host "  백업했어요: $backup" -ForegroundColor Green }
        }
        Remove-Path $DataDir "대화·기억·캘린더·설정"
    } else { $Kept.Add("대화·기억·캘린더·설정 ($DataDir)") }
} else { Write-Host "  없어요." }

# ---------------------------------------------------------------- 2. 대화 모델
Step "2. 대화 모델 ($($AppModels -join ', '))"
$ollamaOk = Test-Path $OllamaExe
$installed = @()
if ($ollamaOk) {
    try {
        $list = & $OllamaExe list 2>$null
        $installed = @($list | Select-Object -Skip 1 | ForEach-Object { ($_ -split '\s+')[0] } | Where-Object { $_ })
    } catch { $installed = @() }
}
$mine   = @($installed | Where-Object { $AppModels -contains $_ -or $AppModels -contains ($_ -replace ':latest$', '') })
$others = @($installed | Where-Object { $mine -notcontains $_ })
if (-not $ollamaOk) {
    Write-Host "  Ollama가 없어서 확인할 수 없어요."
} elseif ($mine.Count -eq 0) {
    Write-Host "  이 앱의 모델이 없어요."
} else {
    Write-Host "  설치된 이 앱의 모델: $($mine -join ', ')  (모델 폴더 전체 $(SizeText (Join-Path $OllamaDir 'models')))"
    if ($others.Count -gt 0) { Write-Host "  다른 모델도 있어요 (지우지 않아요): $($others -join ', ')" -ForegroundColor Yellow }
    if (Ask "  이 앱의 모델을 지울까요?") {
        foreach ($m in $mine) {
            if ($DryRun) { Write-Host "  [연습] ollama rm $m" -ForegroundColor DarkYellow }
            else { & $OllamaExe rm $m | Out-Null; Write-Host "  지웠어요: $m" -ForegroundColor Green }
        }
        $Done.Add("대화 모델 ($($mine -join ', '))")
    } else { $Kept.Add("대화 모델 ($($mine -join ', '))") }
}

# ---------------------------------------------------------------- 3. Ollama 프로그램
Step "3. Ollama 프로그램"
if ($ollamaOk) {
    if ($others.Count -gt 0) {
        Write-Host "  다른 모델($($others -join ', '))을 쓰는 중이라면 Ollama는 남겨 두세요." -ForegroundColor Yellow
    }
    if (Ask "  Ollama를 제거할까요?") {
        if ($DryRun) {
            Write-Host "  [연습] winget uninstall --id Ollama.Ollama" -ForegroundColor DarkYellow
        } else {
            Get-Process -Name "ollama*" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
            $winget = Get-Command winget -ErrorAction SilentlyContinue
            if ($winget) {
                & winget uninstall --id Ollama.Ollama --silent
                if ($LASTEXITCODE -ne 0) { Write-Host "  자동 제거가 안 됐어요. 설정 → 앱 → 설치된 앱에서 'Ollama'를 제거해 주세요." -ForegroundColor Yellow }
            } else {
                Write-Host "  설정 → 앱 → 설치된 앱에서 'Ollama'를 제거해 주세요." -ForegroundColor Yellow
            }
        }
        $Done.Add("Ollama 프로그램")
        Remove-Path $OllamaLogs "Ollama 로그"
        if (Test-Path $OllamaDir) {
            if ($others.Count -gt 0) {
                Write-Host "  $OllamaDir 폴더에는 다른 모델이 남아 있어서 지우지 않았어요." -ForegroundColor Yellow
                $Kept.Add("Ollama 폴더 ($OllamaDir, 다른 모델 포함)")
            } elseif (Ask "  Ollama 데이터 폴더($OllamaDir, $(SizeText $OllamaDir))도 지울까요?") {
                Remove-Path $OllamaDir "Ollama 데이터 폴더"
            } else { $Kept.Add("Ollama 데이터 폴더 ($OllamaDir)") }
        }
    } else { $Kept.Add("Ollama 프로그램") }
} else { Write-Host "  설치되어 있지 않아요." }

# ---------------------------------------------------------------- 4. 음성 인식 모델
Step "4. 음성 인식 모델  ($WhisperDir, $(SizeText $WhisperDir))"
if (Test-Path $WhisperDir) {
    if (Ask "  지울까요?") { Remove-Path $WhisperDir "음성 인식 모델" } else { $Kept.Add("음성 인식 모델 ($WhisperDir)") }
} else { Write-Host "  없어요." }

# ---------------------------------------------------------------- 5-0. 윈도우 시작 시 자동 실행 등록
$RunKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
$RunName = "LocalAIAssistant"
if (Get-ItemProperty -Path $RunKey -Name $RunName -ErrorAction SilentlyContinue) {
    Step "윈도우를 켜면 앱이 자동 실행되도록 등록되어 있어요"
    if (Ask "  등록을 지울까요? (앱 폴더를 지운다면 꼭 지우세요)") {
        if ($DryRun) { Write-Host "  [연습] 지울 예정: 레지스트리 $RunKey\$RunName" -ForegroundColor DarkYellow }
        else { Remove-ItemProperty -Path $RunKey -Name $RunName; Write-Host "  지웠어요: 자동 실행 등록" -ForegroundColor Green }
        $Done.Add("자동 실행 등록")
    } else { $Kept.Add("자동 실행 등록") }
}

# ---------------------------------------------------------------- 5. 앱 폴더 (마지막)
Step "5. 앱 폴더  ($AppDir, $(SizeText $AppDir))"
Write-Host "  앱 코드와 Python 패키지예요. 이 스크립트도 이 폴더 안에 있어요."
$removeApp = Ask "  지울까요?"
if (-not $removeApp) { $Kept.Add("앱 폴더 ($AppDir)") }

# ---------------------------------------------------------------- 정리
Write-Host ""
Write-Host "=========================================" -ForegroundColor Cyan
if ($Done.Count -gt 0 -or $removeApp) {
    Write-Host ("지운 것: " + (@($Done) + @($(if ($removeApp) { "앱 폴더 (창을 닫으면 지워져요)" })) -join ", ")) -ForegroundColor Green
} else { Write-Host "아무것도 지우지 않았어요." }
if ($Kept.Count -gt 0) { Write-Host ("남긴 것: " + ($Kept -join ", ")) }
Write-Host "=========================================" -ForegroundColor Cyan

if ($removeApp) {
    if ($DryRun) {
        Write-Host "[연습] 이 창이 닫히면 앱 폴더를 지울 예정: $AppDir" -ForegroundColor DarkYellow
    } else {
        # 이 스크립트가 폴더 안에서 실행 중이라 바로 못 지운다 → 창이 닫힌 뒤 따로 지운다
        $cmd = "/c timeout /t 3 /nobreak >nul & rmdir /s /q `"$AppDir`""
        Start-Process -FilePath "cmd.exe" -ArgumentList $cmd -WindowStyle Hidden -WorkingDirectory $env:TEMP
        Write-Host "이 창을 닫으면 몇 초 뒤 앱 폴더가 지워져요."
    }
}
if (-not $AutoAnswer) { Read-Host "Enter를 누르면 닫혀요" | Out-Null }
