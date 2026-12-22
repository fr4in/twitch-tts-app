# Twitch TTS — установка локальных моделей TTS (Supertonic 3 и Piper).
#
# Скрипт только скачивает файлы моделей в папку models\ и проверяет SHA-256:
# ничего не устанавливает в Windows и реестр, не создаёт служб и автозапуска,
# не отправляет ваши данные. Скачиваются только веса голосов (ONNX и JSON)
# и карточки лицензий из официальных репозиториев Hugging Face:
#   supertone-oss-archive/supertonic-3 и rhasspy/piper-voices.
# Среди загружаемых файлов нет exe, dll и установщиков.
#
# Скачивает закреплённые версии моделей с Hugging Face и проверяет SHA-256.
# При запуске рядом с TwitchTTS.exe кладёт модели в models\ рядом с exe;
# при запуске из репозитория (tools\install_models.ps1) — в models\ в корне.
#
# Примеры:
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\install_models.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\install_models.ps1 -Only piper
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\install_models.ps1 -Force
#
# Параметры:
#   -Only all|supertonic|piper   какие модели скачать (по умолчанию all)
#   -Force                       перекачать файлы, даже если они уже есть
#   -ModelsDir <путь>            другая папка models (по умолчанию рядом со скриптом)

[CmdletBinding()]
param(
    [ValidateSet("all", "supertonic", "piper")]
    [string]$Only = "all",
    [switch]$Force,
    [string]$ModelsDir = ""
)

$ErrorActionPreference = "Stop"
try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
} catch { }

$scriptDir = $PSScriptRoot
if (-not $scriptDir) { $scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path }
if (-not $ModelsDir) {
    $parentDir = Split-Path -Parent $scriptDir
    if ((Split-Path -Leaf $scriptDir) -eq "tools" -and (Test-Path (Join-Path $parentDir "main.py"))) {
        $ModelsDir = Join-Path $parentDir "models"
    } else {
        $ModelsDir = Join-Path $scriptDir "models"
    }
}

# Закреплённые версии (Hugging Face commit revision) и SHA-256 каждого файла.
# Чтобы обновить модели: поменяйте Url на новый commit, пересчитайте Size/Sha256.
$FILES = @(
    @{ Group = "supertonic"; Target = "supertonic-3/LICENSE"; Url = "https://huggingface.co/supertone-oss-archive/supertonic-3/resolve/aafc6e32416a594460b32413efc49d7fe4ce6d46/LICENSE"; Size = 15007; Sha256 = "0d944a9110fed9a9602d60e0423a272903e7bd21ab060490774efc77c2275e9f" }
    @{ Group = "supertonic"; Target = "supertonic-3/config.json"; Url = "https://huggingface.co/supertone-oss-archive/supertonic-3/resolve/aafc6e32416a594460b32413efc49d7fe4ce6d46/config.json"; Size = 174; Sha256 = "4099082b107a9d4029849ac76b89eca65e03732660969c2babe5bf308c7357f2" }
    @{ Group = "supertonic"; Target = "supertonic-3/onnx/duration_predictor.onnx"; Url = "https://huggingface.co/supertone-oss-archive/supertonic-3/resolve/aafc6e32416a594460b32413efc49d7fe4ce6d46/onnx/duration_predictor.onnx"; Size = 3700147; Sha256 = "c3eb91414d5ff8a7a239b7fe9e34e7e2bf8a8140d8375ffb14718b1c639325db" }
    @{ Group = "supertonic"; Target = "supertonic-3/onnx/text_encoder.onnx"; Url = "https://huggingface.co/supertone-oss-archive/supertonic-3/resolve/aafc6e32416a594460b32413efc49d7fe4ce6d46/onnx/text_encoder.onnx"; Size = 36416150; Sha256 = "c7befd5ea8c3119769e8a6c1486c4edc6a3bc8365c67621c881bbb774b9902ff" }
    @{ Group = "supertonic"; Target = "supertonic-3/onnx/tts.json"; Url = "https://huggingface.co/supertone-oss-archive/supertonic-3/resolve/aafc6e32416a594460b32413efc49d7fe4ce6d46/onnx/tts.json"; Size = 8253; Sha256 = "42078d3aef1cd43ab43021f3c54f47d2d75ceb4e75f627f118890128b06a0d09" }
    @{ Group = "supertonic"; Target = "supertonic-3/onnx/unicode_indexer.json"; Url = "https://huggingface.co/supertone-oss-archive/supertonic-3/resolve/aafc6e32416a594460b32413efc49d7fe4ce6d46/onnx/unicode_indexer.json"; Size = 277676; Sha256 = "9bf7346e43883a81f8645c81224f786d43c5b57f3641f6e7671a7d6c493cb24f" }
    @{ Group = "supertonic"; Target = "supertonic-3/onnx/vector_estimator.onnx"; Url = "https://huggingface.co/supertone-oss-archive/supertonic-3/resolve/aafc6e32416a594460b32413efc49d7fe4ce6d46/onnx/vector_estimator.onnx"; Size = 256534781; Sha256 = "883ac868ea0275ef0e991524dc64f16b3c0376efd7c320af6b53f5b780d7c61c" }
    @{ Group = "supertonic"; Target = "supertonic-3/onnx/vocoder.onnx"; Url = "https://huggingface.co/supertone-oss-archive/supertonic-3/resolve/aafc6e32416a594460b32413efc49d7fe4ce6d46/onnx/vocoder.onnx"; Size = 101424195; Sha256 = "085de76dd8e8d5836d6ca66826601f615939218f90e519f70ee8a36ed2a4c4ba" }
    @{ Group = "supertonic"; Target = "supertonic-3/voice_styles/F1.json"; Url = "https://huggingface.co/supertone-oss-archive/supertonic-3/resolve/aafc6e32416a594460b32413efc49d7fe4ce6d46/voice_styles/F1.json"; Size = 292046; Sha256 = "bbdec6ee00231c2c742ad05483df5334cab3b52fda3ba38e6a07059c4563dbc2" }
    @{ Group = "supertonic"; Target = "supertonic-3/voice_styles/F2.json"; Url = "https://huggingface.co/supertone-oss-archive/supertonic-3/resolve/aafc6e32416a594460b32413efc49d7fe4ce6d46/voice_styles/F2.json"; Size = 292423; Sha256 = "7c722c6a72707b1a77f035d67f0d1351ba187738e06f7683e8c72b1df3477fc6" }
    @{ Group = "supertonic"; Target = "supertonic-3/voice_styles/F3.json"; Url = "https://huggingface.co/supertone-oss-archive/supertonic-3/resolve/aafc6e32416a594460b32413efc49d7fe4ce6d46/voice_styles/F3.json"; Size = 290794; Sha256 = "12f6ef2573baa2defa1128069cb59f203e3ab67c92af77b42df8a0e3a2f7c6ab" }
    @{ Group = "supertonic"; Target = "supertonic-3/voice_styles/F4.json"; Url = "https://huggingface.co/supertone-oss-archive/supertonic-3/resolve/aafc6e32416a594460b32413efc49d7fe4ce6d46/voice_styles/F4.json"; Size = 291808; Sha256 = "c2fa764c1225a76dfc3e2c73e8aa4f70d9ee48793860eb34c295fff01c2e032b" }
    @{ Group = "supertonic"; Target = "supertonic-3/voice_styles/F5.json"; Url = "https://huggingface.co/supertone-oss-archive/supertonic-3/resolve/aafc6e32416a594460b32413efc49d7fe4ce6d46/voice_styles/F5.json"; Size = 291479; Sha256 = "45966e73316415626cf41a7d1c6f3b4c70dbc1ba2bee5c1978ef0ce33244fc8d" }
    @{ Group = "supertonic"; Target = "supertonic-3/voice_styles/M1.json"; Url = "https://huggingface.co/supertone-oss-archive/supertonic-3/resolve/aafc6e32416a594460b32413efc49d7fe4ce6d46/voice_styles/M1.json"; Size = 291748; Sha256 = "e35604687f5d23694b8e91593a93eec0e4eca6c0b02bb8ed69139ab2ea6b0a5b" }
    @{ Group = "supertonic"; Target = "supertonic-3/voice_styles/M2.json"; Url = "https://huggingface.co/supertone-oss-archive/supertonic-3/resolve/aafc6e32416a594460b32413efc49d7fe4ce6d46/voice_styles/M2.json"; Size = 292055; Sha256 = "b76cbf62bac707c710cf0ae5aba5e31eea1a6339a9734bfae33ab98499534a50" }
    @{ Group = "supertonic"; Target = "supertonic-3/voice_styles/M3.json"; Url = "https://huggingface.co/supertone-oss-archive/supertonic-3/resolve/aafc6e32416a594460b32413efc49d7fe4ce6d46/voice_styles/M3.json"; Size = 290198; Sha256 = "ea1ac35ccb91b0d7ecad533a2fbd0eec10c91513d8951e3b25fbba99954e159b" }
    @{ Group = "supertonic"; Target = "supertonic-3/voice_styles/M4.json"; Url = "https://huggingface.co/supertone-oss-archive/supertonic-3/resolve/aafc6e32416a594460b32413efc49d7fe4ce6d46/voice_styles/M4.json"; Size = 291522; Sha256 = "ca8eefad4fcd989c9379032ff3e50738adc547eeb5e221b82593a6d7b3bac303" }
    @{ Group = "supertonic"; Target = "supertonic-3/voice_styles/M5.json"; Url = "https://huggingface.co/supertone-oss-archive/supertonic-3/resolve/aafc6e32416a594460b32413efc49d7fe4ce6d46/voice_styles/M5.json"; Size = 291469; Sha256 = "dd22b92740314321f8ae11c5e87f8dd60d060f15dd3a632b5adf77f471f77af2" }
    @{ Group = "piper"; Target = "piper/ru_RU-natasha-medium.MODEL_CARD"; Url = "https://huggingface.co/rhasspy/piper-voices/resolve/97f2183611472245675bc257b5849a85ad0e853e/ru/ru_RU/natasha/medium/MODEL_CARD"; Size = 494; Sha256 = "eea51aef83f0028269e885d3552bbfcbcfa89426b2ee7f4fd39a322c568cc5a6" }
    @{ Group = "piper"; Target = "piper/ru_RU-natasha-medium.onnx"; Url = "https://huggingface.co/rhasspy/piper-voices/resolve/97f2183611472245675bc257b5849a85ad0e853e/ru/ru_RU/natasha/medium/ru_RU-natasha-medium.onnx"; Size = 63221984; Sha256 = "e8b6fda373e043e0e45d806c92eb782aec3b92e7c04633f44eecde6cd9538b7e" }
    @{ Group = "piper"; Target = "piper/ru_RU-natasha-medium.onnx.json"; Url = "https://huggingface.co/rhasspy/piper-voices/resolve/97f2183611472245675bc257b5849a85ad0e853e/ru/ru_RU/natasha/medium/ru_RU-natasha-medium.onnx.json"; Size = 6205; Sha256 = "f3d579337ceba34873c7ef473c522eb83d00587e09863b7991afdc886846e64c" }
    @{ Group = "piper"; Target = "piper/ru_RU-irina-medium.MODEL_CARD"; Url = "https://huggingface.co/rhasspy/piper-voices/resolve/97f2183611472245675bc257b5849a85ad0e853e/ru/ru_RU/irina/medium/MODEL_CARD"; Size = 448; Sha256 = "7c600e11a097c8a4ef23d37cdc3b728133b78bbe97cd832b218e832e9b438cdd" }
    @{ Group = "piper"; Target = "piper/ru_RU-irina-medium.onnx"; Url = "https://huggingface.co/rhasspy/piper-voices/resolve/97f2183611472245675bc257b5849a85ad0e853e/ru/ru_RU/irina/medium/ru_RU-irina-medium.onnx"; Size = 63221984; Sha256 = "4b728cb782e535c3042df35a7f29c08a720e72ceb3ad681d5bc786db4011fadd" }
    @{ Group = "piper"; Target = "piper/ru_RU-irina-medium.onnx.json"; Url = "https://huggingface.co/rhasspy/piper-voices/resolve/97f2183611472245675bc257b5849a85ad0e853e/ru/ru_RU/irina/medium/ru_RU-irina-medium.onnx.json"; Size = 6142; Sha256 = "f525573fbc96f2f8c07cb4a1299496bd1aee3b807c81a27f408a6a282310491f" }
    @{ Group = "piper"; Target = "piper/ru_RU-ruslan-medium.MODEL_CARD"; Url = "https://huggingface.co/rhasspy/piper-voices/resolve/97f2183611472245675bc257b5849a85ad0e853e/ru/ru_RU/ruslan/medium/MODEL_CARD"; Size = 455; Sha256 = "89974ab2c21cee79727d1a032877f205c42e814ea2250fe0b503c8a3998e4227" }
    @{ Group = "piper"; Target = "piper/ru_RU-ruslan-medium.onnx"; Url = "https://huggingface.co/rhasspy/piper-voices/resolve/97f2183611472245675bc257b5849a85ad0e853e/ru/ru_RU/ruslan/medium/ru_RU-ruslan-medium.onnx"; Size = 63221984; Sha256 = "0e1ca670683224328d07a6b28d45295dd00de18f50d4b94b62882b8e39681ffa" }
    @{ Group = "piper"; Target = "piper/ru_RU-ruslan-medium.onnx.json"; Url = "https://huggingface.co/rhasspy/piper-voices/resolve/97f2183611472245675bc257b5849a85ad0e853e/ru/ru_RU/ruslan/medium/ru_RU-ruslan-medium.onnx.json"; Size = 6216; Sha256 = "430d08ebafe33b6d187a7d7918517b9ab410534230d426db94452b32ebb13de1" }
    @{ Group = "piper"; Target = "piper/ru_RU-dmitri-medium.MODEL_CARD"; Url = "https://huggingface.co/rhasspy/piper-voices/resolve/97f2183611472245675bc257b5849a85ad0e853e/ru/ru_RU/dmitri/medium/MODEL_CARD"; Size = 454; Sha256 = "4da875aca6642bd96f0327705e874cbbcc44bc1790ee1d08b3fc0eb266523e5d" }
    @{ Group = "piper"; Target = "piper/ru_RU-dmitri-medium.onnx"; Url = "https://huggingface.co/rhasspy/piper-voices/resolve/97f2183611472245675bc257b5849a85ad0e853e/ru/ru_RU/dmitri/medium/ru_RU-dmitri-medium.onnx"; Size = 63221984; Sha256 = "9ed9941bac7373f2ec1be36627e0e71a349a59ca5522d4363fd50701db05193a" }
    @{ Group = "piper"; Target = "piper/ru_RU-dmitri-medium.onnx.json"; Url = "https://huggingface.co/rhasspy/piper-voices/resolve/97f2183611472245675bc257b5849a85ad0e853e/ru/ru_RU/dmitri/medium/ru_RU-dmitri-medium.onnx.json"; Size = 6197; Sha256 = "c3741c9c1558fc38e902fd80d39155c32a7d019d7d17e3a43eac66b7bd3fbe09" }
    @{ Group = "piper"; Target = "piper/ru_RU-denis-medium.MODEL_CARD"; Url = "https://huggingface.co/rhasspy/piper-voices/resolve/97f2183611472245675bc257b5849a85ad0e853e/ru/ru_RU/denis/medium/MODEL_CARD"; Size = 418; Sha256 = "917110d5056810771fd3daea2644bbadf1341816b7631f2043b33be245903432" }
    @{ Group = "piper"; Target = "piper/ru_RU-denis-medium.onnx"; Url = "https://huggingface.co/rhasspy/piper-voices/resolve/97f2183611472245675bc257b5849a85ad0e853e/ru/ru_RU/denis/medium/ru_RU-denis-medium.onnx"; Size = 63221984; Sha256 = "879bc365cb14d1380e3f5ed6044162ccf54c99f6161871569b7f830aec3ce841" }
    @{ Group = "piper"; Target = "piper/ru_RU-denis-medium.onnx.json"; Url = "https://huggingface.co/rhasspy/piper-voices/resolve/97f2183611472245675bc257b5849a85ad0e853e/ru/ru_RU/denis/medium/ru_RU-denis-medium.onnx.json"; Size = 6196; Sha256 = "5891b94580ae739a8cdc5d17591db6800333f85164d13599aca893883d99b9eb" }
)

function Get-Sha256 {
    param([string]$Path)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $stream = [System.IO.File]::OpenRead($Path)
        try { $hash = $sha.ComputeHash($stream) } finally { $stream.Dispose() }
    } finally {
        $sha.Dispose()
    }
    return ([System.BitConverter]::ToString($hash) -replace "-", "").ToLowerInvariant()
}

function Format-SizeMb {
    param([double]$Bytes)
    return "{0:N1}" -f ($Bytes / 1MB)
}

function Save-Download {
    param([string]$Url, [string]$Destination, [long]$ExpectedSize)
    $request = [System.Net.HttpWebRequest]::Create($Url)
    $request.UserAgent = "TwitchTTS-model-installer/1.0"
    $request.AllowAutoRedirect = $true
    $request.Timeout = 30000
    $request.ReadWriteTimeout = 120000
    $response = $request.GetResponse()
    try {
        $total = [long]$response.ContentLength
        if ($total -le 0) { $total = $ExpectedSize }
        $inputStream = $response.GetResponseStream()
        $outputStream = [System.IO.File]::Create($Destination)
        try {
            $buffer = New-Object byte[] (256 * 1024)
            $done = [long]0
            $lastReport = [DateTime]::UtcNow
            while (($read = $inputStream.Read($buffer, 0, $buffer.Length)) -gt 0) {
                $outputStream.Write($buffer, 0, $read)
                $done += $read
                $now = [DateTime]::UtcNow
                if (($now - $lastReport).TotalMilliseconds -ge 300) {
                    $pct = 0
                    if ($total -gt 0) {
                        $pct = [int][Math]::Min(100, [Math]::Floor($done * 100.0 / $total))
                    }
                    Write-Host ("`r    {0,8} / {1,8} МБ  {2,3}%" -f (Format-SizeMb $done), (Format-SizeMb $total), $pct) -NoNewline
                    $lastReport = $now
                }
            }
            if ($total -gt 0) {
                Write-Host ("`r    {0,8} / {1,8} МБ  100%" -f (Format-SizeMb $done), (Format-SizeMb $total))
            } else {
                Write-Host ("`r    {0,8} МБ" -f (Format-SizeMb $done))
            }
        } finally {
            $outputStream.Dispose()
            $inputStream.Dispose()
        }
    } finally {
        $response.Close()
    }
}

$selected = @($FILES | Where-Object { $Only -eq "all" -or $_.Group -eq $Only })
if ($selected.Count -eq 0) {
    Write-Host "Нет файлов для выбранного набора: $Only"
    exit 1
}

$totalBytes = 0
foreach ($item in $selected) { $totalBytes += [long]$item.Size }
Write-Host ("Twitch TTS — локальные модели: {0} файлов, ~{1} МБ" -f $selected.Count, (Format-SizeMb $totalBytes))
Write-Host ("Папка: {0}" -f $ModelsDir)

$downloaded = 0
$skipped = 0
$mismatched = @()
$failed = @()
$index = 0
foreach ($file in $selected) {
    $index += 1
    $target = Join-Path $ModelsDir ($file.Target -replace "/", [System.IO.Path]::DirectorySeparatorChar)
    $dir = Split-Path -Parent $target
    if (-not (Test-Path -LiteralPath $dir)) {
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
    }
    $label = "[{0}/{1}] {2}" -f $index, $selected.Count, $file.Target

    if ((Test-Path -LiteralPath $target) -and (-not $Force)) {
        $existing = Get-Item -LiteralPath $target
        if ($existing.Length -eq [long]$file.Size -and (Get-Sha256 $target) -eq $file.Sha256) {
            Write-Host ("{0} — уже установлен" -f $label)
            $skipped += 1
        } else {
            Write-Host ("{0} — файл уже есть, но не совпадает с закреплённой версией (запустите с -Force для перезаписи)" -f $label) -ForegroundColor Yellow
            $mismatched += $file.Target
        }
        continue
    }

    Write-Host ("{0}  ({1} МБ)" -f $label, (Format-SizeMb ([double]$file.Size)))
    $part = $target + ".part"
    if (Test-Path -LiteralPath $part) { Remove-Item -Force -LiteralPath $part }
    try {
        Save-Download -Url $file.Url -Destination $part -ExpectedSize ([long]$file.Size)
        $actualSize = (Get-Item -LiteralPath $part).Length
        if ($actualSize -ne [long]$file.Size) {
            throw ("размер не совпал: получено {0} байт, ожидалось {1}" -f $actualSize, $file.Size)
        }
        $actualHash = Get-Sha256 $part
        if ($actualHash -ne $file.Sha256) {
            throw ("SHA-256 не совпал: получено {0}" -f $actualHash)
        }
        Move-Item -Force -LiteralPath $part -Destination $target
        $downloaded += 1
    } catch {
        if (Test-Path -LiteralPath $part) { Remove-Item -Force -LiteralPath $part -ErrorAction SilentlyContinue }
        Write-Host ("    Ошибка: {0}" -f $_.Exception.Message) -ForegroundColor Red
        $failed += $file.Target
    }
}

Write-Host ""
Write-Host ("Готово: скачано {0}, пропущено {1}, не совпало {2}, ошибок {3}." -f $downloaded, $skipped, $mismatched.Count, $failed.Count)
if ($mismatched.Count -gt 0) {
    Write-Host "Файлы, не совпавшие с закреплённой версией:" -ForegroundColor Yellow
    foreach ($item in $mismatched) { Write-Host ("  - {0}" -f $item) }
    Write-Host "Запустите скрипт с -Force, чтобы перекачать их (текущие файлы будут заменены)."
}
if ($failed.Count -gt 0) {
    Write-Host "Не удалось скачать:" -ForegroundColor Red
    foreach ($item in $failed) { Write-Host ("  - {0}" -f $item) }
    Write-Host "Проверьте подключение к интернету и запустите скрипт ещё раз: уже скачанные файлы повторно не загружаются."
}
if ($failed.Count -gt 0 -or $mismatched.Count -gt 0) {
    exit 1
}
Write-Host "Перезапустите TwitchTTS — локальные голоса появятся в разделе «Голоса»."
