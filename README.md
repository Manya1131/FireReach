# 🔥 FireReach — Autonomous B2B Outreach Engine

FireReach is an AI-powered B2B outreach system. You type one ICP, it finds companies,
discovers decision-maker emails, harvests live buyer signals, writes personalized emails,
and asks for your approval before sending.

---

## 📁 Project Structure

```
firereach/
├── .env                    ← Your API keys (fill this in)
├── backend/
│   ├── main.py             ← FastAPI server + all endpoints
│   ├── agent.py            ← Groq tool-calling loop + SSE streaming
│   ├── tools.py            ← 6 tool functions (finder, emails, signals, research, send)
│   ├── memory.py           ← MongoDB Atlas integration
│   └── requirements.txt
└── frontend/
    └── index.html          ← Full dark-theme dashboard (single file)
```

---

## 🔑 API Keys Required

| Key | Where to get | Cost |
|-----|-------------|------|
| `GROQ_API_KEY` | console.groq.com | Free |
| `SERPER_API_KEY` | serper.dev | Free (2500 req) |
| `HUNTER_API_KEY` | hunter.io | Free (25 searches/mo) |
| `GMAIL_USER` | Your Gmail address | Free |
| `GMAIL_APP_PASSWORD` | myaccount.google.com → Security → App Passwords | Free |
| `MONGO_URI` | cloud.mongodb.com (free cluster) | Free |

---

## ⚙️ Setup (Windows)

```cmd
# 1. Open the firereach folder
cd firereach

# 2. Create virtual environment
python -m venv venv

# 3. Activate it
venv\Scripts\activate

# 4. Install dependencies
cd backend
pip install -r requirements.txt

# 5. Fill in your .env file (see below)
# Edit firereach\.env with your API keys

# 6. Run
python main.py

# 7. Open browser
# http://localhost:8000
```

---

## ⚙️ Setup (Mac/Linux)

```bash
cd firereach
python3 -m venv venv
source venv/bin/activate
cd backend
pip install -r requirements.txt
# Fill in .env
python main.py
# Open http://localhost:8000
```

---

## 📝 .env Format

```env
GROQ_API_KEY=your_groq_key
SERPER_API_KEY=your_serper_key
HUNTER_API_KEY=your_hunter_key
GMAIL_USER=yourname@gmail.com
GMAIL_APP_PASSWORD=abcdefghijklmnop
MONGO_URI=mongodb+srv://username:SimplePass123@cluster.mongodb.net/?appName=firereach
```

> ⚠️ **Windows MongoDB**: Use a simple password with NO special characters (@, #, !, %, &, *).
> Good: `Firereach2025` | Bad: `Fire@reach#123`

---

## 🍃 MongoDB Atlas Setup (Free)

1. Go to cloud.mongodb.com → Sign up → Create free cluster
2. **Database Access** → Add Database User
   - Username: `firereach` (or anything)
   - Password: simple, NO special chars (e.g. `Firereach2025`)
   - Role: **Atlas Admin**
3. **Network Access** → Add IP → Allow Access from Anywhere (`0.0.0.0/0`)
4. **Clusters** → Connect → Drivers → Python
5. Copy connection string, replace `<password>` with your password
6. Paste as `MONGO_URI` in `.env`

---

## 📧 Gmail App Password Setup

1. Go to myaccount.google.com → Security
2. Enable 2-Step Verification
3. Search "App Passwords" → Create → name it "FireReach"
4. Copy the 16-character password (remove spaces)
5. Add to `.env` as `GMAIL_APP_PASSWORD`

---

## 🐛 Windows Troubleshooting

| Error | Fix |
|-------|-----|
| `"proxies" TypeError` | `pip uninstall groq httpx -y && pip install httpx==0.27.2 groq==0.11.0` |
| MongoDB SSL handshake failed | `pip install certifi` (already in requirements) |
| MongoDB Authentication failed | Use simple password — no special characters |
| Port already in use | Change port: `uvicorn main:app --host 0.0.0.0 --port 8001` |
| Module not found | `pip install fastapi uvicorn groq httpx python-dotenv pydantic pymongo certifi` |

---

## 🧪 Test ICP

```
We sell high-end cybersecurity training to Series B startups
```

**Expected flow:**
1. Agent finds 3 Series B startups with growth signals
2. Discovers decision-maker emails via Hunter.io
3. Harvests signals: funding, hiring, news, leadership
4. Generates account brief connecting signals to your offer
5. Shows approval panel with personalized email
6. On approval → sends email via Gmail SMTP
7. Saves campaign to MongoDB
8. Next time same ICP → 🧠 Memory banner → resend instantly

---

## 🔌 API Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/` | Dashboard UI |
| GET | `/health` | Health check |
| POST | `/api/check-memory` | Check for similar ICP in DB |
| POST | `/api/run` | Stream SSE agent events |
| POST | `/api/confirm` | Send approved emails |
| POST | `/api/resend` | Resend previous campaign |
| GET | `/api/history/emails` | Sent email history |
| GET | `/api/history/campaigns` | Campaign history |
| GET | `/api/history/searches` | ICP search log |
