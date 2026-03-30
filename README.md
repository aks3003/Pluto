# 🚀 Pluto v2 — Your AI Coding Agent

**Code from your phone. Pluto writes, edits, and manages your codebase — you approve from Telegram.**

Pluto is a production-grade AI coding agent that runs on your laptop and takes instructions via Telegram. Tell it what to build, review the changes, approve or reject — all from your phone while grabbing coffee.

---

## ⚡ Quick Start (5 minutes)

### 1. Prerequisites

- **Python 3.11** (via Conda: `conda create -n pluto python=3.11 -y`)
- **Ollama** running locally with a model pulled
- **Telegram** account

### 2. Get Your Telegram Bot

1. Open Telegram and search for **@BotFather**
2. Send `/newbot`
3. Choose a name (e.g., "My Pluto Agent")
4. Choose a username (e.g., `my_pluto_bot`)
5. Copy the **bot token** — you'll need it

### 3. Get Your Telegram User ID

1. Search for **@userinfobot** on Telegram
2. Send `/start`
3. It replies with your **user ID** (a number like `123456789`)

### 4. Set Environment Variables

**Windows (CMD):**
```cmd
set AI_PROVIDER=ollama
set AI_MODEL=qwen2.5-coder:7b
set TELEGRAM_TOKEN=7123456789:AAHxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
set ALLOWED_USER_IDS=123456789
set PROJECT_ROOT=C:\Users\akshi\projects\myapp
```

**Windows (PowerShell):**
```powershell
$env:AI_PROVIDER="ollama"
$env:AI_MODEL="qwen2.5-coder:7b"
$env:TELEGRAM_TOKEN="7123456789:AAHxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
$env:ALLOWED_USER_IDS="123456789"
$env:PROJECT_ROOT="C:\Users\akshi\projects\myapp"
```

> 💡 **Tip:** Create a `start_pluto.bat` file so you don't retype these every time. See [Batch File Setup](#batch-file-setup) below.

### 5. Start Ollama

Make sure Ollama is running in another terminal:
```cmd
ollama serve
```

### 6. Run Smoke Test

```cmd
conda activate pluto
cd C:\Users\akshi\Pluto
python main.py --check
```

You should see:
```
🔍 Pluto v2 — Smoke Test

[1/6] Config .............. ✅ Valid (provider=ollama, model=qwen2.5-coder:7b)
[2/6] Database ............ ✅ Connected, schema v1, WAL mode
[3/6] Provider API ........ ✅ ollama responded
[4/6] Git ................. ✅ git works
[5/6] Telegram ............ ✅ Bot: @my_pluto_bot
[6/6] Project ............. ✅ 42 files in C:\Users\akshi\projects\myapp

✅ All checks passed — ready to start: python main.py
```

### 7. Start Pluto

```cmd
python main.py
```

Now open Telegram, find your bot, and send `/start` 🎉

---

## 💬 What You Can Tell Pluto

### Reading & Understanding Code

| Message | What Pluto Does |
|---|---|
| "Show me the project structure" | Lists all files as a tree |
| "Read src/app.py" | Shows file with line numbers |
| "Search for 'login' in the codebase" | Finds all occurrences |
| "Show git status" | Shows modified/added/deleted files |
| "Show git diff" | Shows current changes |
| "What does the auth module do?" | Reads + explains the code |

### Writing & Editing Code

| Message | What Pluto Does |
|---|---|
| "Create a new file src/utils.py with a logger" | Creates the file |
| "Add error handling to the login function" | Reads file → edits it |
| "Fix the bug in routes/api.js" | Reads → diagnoses → patches |
| "Refactor the database module to use async" | Multi-file refactor |
| "Add a /health endpoint to the Express app" | Writes code + tests |

### Running Commands

| Message | What Pluto Does |
|---|---|
| "Run the tests" | `npm test` / `pytest` |
| "Install express" | `npm install express` |
| "Start the dev server" | Starts in background, shows logs |
| "Show server logs" | Tails the log file |
| "Stop the dev server" | Kills the process |
| "Commit the changes" | `git add + commit` with message |

### Server Management

| Message | What Pluto Does |
|---|---|
| "Start the dev server" | Background process, tracked by PID |
| "Is the server running?" | Status check |
| "Show me the server logs" | Last 30 lines of output |
| "Restart the server" | Stop → Start |
| "Stop all servers" | Kills everything |

### Telegram Commands

| Command | What It Does |
|---|---|
| `/start` | Welcome message + capabilities |
| `/status` | Running servers |
| `/analytics` | Today's stats: messages, tokens, cost |
| `/stopall` | Emergency kill all servers |

---

## 🔄 Switching AI Providers

### Ollama (Free, Local, Offline)

```cmd
set AI_PROVIDER=ollama
set AI_MODEL=qwen2.5-coder:7b
```

No API key needed. Must have Ollama running (`ollama serve`).

**Other good Ollama models:**
- `qwen2.5-coder:14b` — Better quality, needs ~10GB RAM
- `deepseek-coder-v2:16b` — Strong at code
- `llama3.3:70b` — Best quality, needs ~40GB RAM

### Mistral (Free API, Cloud)

```cmd
set AI_PROVIDER=mistral
set AI_MODEL=devstral-small-latest
set AI_API_KEY=your_mistral_key
```

Get a free key at [console.mistral.ai](https://console.mistral.ai) → 1,500 requests/day free.

### Groq (Free API, Fast)

```cmd
set AI_PROVIDER=openai
set AI_MODEL=llama-3.3-70b-versatile
set AI_API_KEY=your_groq_key
set AI_BASE_URL=https://api.groq.com/openai/v1
```

Get a free key at [console.groq.com](https://console.groq.com).

### OpenAI (Paid, Best Quality)

```cmd
set AI_PROVIDER=openai
set AI_MODEL=gpt-4o
set AI_API_KEY=your_openai_key
```

---

## 📁 Connecting to Your Codebase

`PROJECT_ROOT` is the folder Pluto works in. It can be any project:

```cmd
:: A Node.js app
set PROJECT_ROOT=C:\Users\akshi\projects\my-express-app

:: A Python project
set PROJECT_ROOT=C:\Users\akshi\projects\my-flask-api

:: A Flutter app
set PROJECT_ROOT=C:\Users\akshi\projects\my-flutter-app
```

**What Pluto can see:**
- All files in the project (respecting `.plutoignore`)
- Git history and diffs
- Running servers and their logs

**What Pluto cannot see:**
- Files outside `PROJECT_ROOT` (sandboxed)
- Files in `.plutoignore` (node_modules, .env, binaries)
- Your secrets (redacted before sending to AI)

### Switching Projects

Stop Pluto → change `PROJECT_ROOT` → start again:
```cmd
set PROJECT_ROOT=C:\Users\akshi\projects\other-project
python main.py
```

---

## 🔒 Security

| Protection | How |
|---|---|
| **Auth** | Only your Telegram ID can use the bot |
| **Path fence** | Cannot access files outside PROJECT_ROOT |
| **Command blocklist** | Blocks `rm -rf /`, `format C:`, fork bombs, etc. |
| **Secret redaction** | API keys, tokens, passwords replaced with `[REDACTED]` before sending to AI |
| **Prompt injection** | File content wrapped in safe delimiters |
| **No shell=True** | Commands split into argv, not passed to shell |

---

## 📊 Dashboard

While Pluto runs, a live dashboard is available at:

```
http://127.0.0.1:7777/dashboard
```

Shows: real-time events, token usage, cost tracking, server status.

API endpoints:
- `GET /api/health` — Health check
- `GET /api/analytics` — Today's stats
- `GET /api/stream` — SSE live event feed

---

## <a name="batch-file-setup"></a>🗂 Batch File Setup (Recommended)

Create `start_pluto.bat` in `C:\Users\akshi\Pluto\`:

```bat
@echo off
call C:\Users\akshi\anaconda3\Scripts\activate.bat pluto

set AI_PROVIDER=ollama
set AI_MODEL=qwen2.5-coder:7b
set TELEGRAM_TOKEN=your_token_here
set ALLOWED_USER_IDS=your_id_here
set PROJECT_ROOT=C:\Users\akshi\projects\myapp

echo Starting Pluto v2...
python main.py
```

Then just double-click `start_pluto.bat` to launch!

---

## 🏗 Architecture

```
Pluto/
├── main.py              # Entry point + --check + graceful shutdown
├── config/              # Settings, validation, OS detection
├── providers/           # AI providers (Mistral, OpenAI, Ollama)
│   └── rate_limiter.py  # Token bucket per-provider
├── security/            # Sandbox, secrets scanner, prompt defense
├── tools/               # File ops, commands, servers, git
│   └── registry.py      # Phase-filtered tool loading
├── agent/               # ReAct loop with circuit breakers
├── observability/       # Structured traces + cost tracking
├── bot/                 # Telegram handlers + auth
├── api/                 # FastAPI + SSE dashboard
├── db/                  # SQLite (WAL mode, 9 tables)
└── .plutoignore         # Files excluded from AI context
```

---

## 🐛 Troubleshooting

| Issue | Fix |
|---|---|
| `Cannot connect to Ollama` | Run `ollama serve` in another terminal |
| `Model not found` | Run `ollama pull qwen2.5-coder:7b` |
| `ALLOWED_USER_IDS required` | Set your Telegram user ID (get from @userinfobot) |
| `Telegram API error` | Check your bot token from @BotFather |
| `Path escapes project root` | Only files inside PROJECT_ROOT are accessible |
| Bot not responding | Check `pluto.log` for errors |
| Budget exceeded | Set `DAILY_TOKEN_BUDGET=0` for unlimited |
