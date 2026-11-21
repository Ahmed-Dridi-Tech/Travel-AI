# Runs the LiveKit voice agent next to uvicorn.
#   .\scripts\start_voice_agent.ps1            connects to LiveKit Cloud and waits for calls (= start)
#   .\scripts\start_voice_agent.ps1 dev        same, verbose (LiveKit 1.8 removed auto-reload: restart after code changes)
#   .\scripts\start_voice_agent.ps1 console    talk to it with this PC's microphone (no LiveKit server)
param([ValidateSet("start", "dev", "console", "download-files")][string]$Mode = "start")

$root = Split-Path $PSScriptRoot -Parent
# a fresh PATH, so ffmpeg (needed by Whisper) is found even in a terminal opened before it was installed
$env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
Set-Location $root
& "$root\.venv\Scripts\python.exe" -m app.voice_agent.livekit_agent $Mode
