import os
import httpx
import smtplib
import json
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from groq import Groq
from dotenv import load_dotenv

load_dotenv(dotenv_path=os.path.join(os.path.dirname(__file__), '..', '.env'))

GROQ_API_KEY = os.getenv("GROQ_API_KEY")
SERPER_API_KEY = os.getenv("SERPER_API_KEY")
HUNTER_API_KEY = os.getenv("HUNTER_API_KEY")
GMAIL_USER = os.getenv("GMAIL_USER")
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD")

groq_client = Groq(api_key=GROQ_API_KEY)


def tool_icp_company_finder(icp: str) -> dict:
    """Find matching companies using Groq + Serper."""
    try:
        # Generate smart search queries
        query_resp = groq_client.chat.completions.create(
            model="llama-3.3-70b-versatile",
            max_tokens=300,
            messages=[
                {
                    "role": "user",
                    "content": (
                        f"Generate exactly 2 Google search queries to find B2B companies matching this ICP: {icp}\n"
                        "Return ONLY a JSON array of 2 strings. Example: [\"query1\", \"query2\"]"
                    ),
                }
            ],
        )
        raw = query_resp.choices[0].message.content.strip()
        # Extract JSON array
        start = raw.find("[")
        end = raw.rfind("]") + 1
        queries = json.loads(raw[start:end]) if start != -1 else [icp]
    except Exception:
        queries = [icp]

    # Search Serper with each query
    all_results = []
    for query in queries[:2]:
        try:
            resp = httpx.post(
                "https://google.serper.dev/search",
                headers={"X-API-KEY": SERPER_API_KEY, "Content-Type": "application/json"},
                json={"q": query, "num": 5},
                timeout=15,
            )
            data = resp.json()
            organic = data.get("organic", [])
            for r in organic:
                all_results.append({
                    "title": r.get("title", ""),
                    "link": r.get("link", ""),
                    "snippet": r.get("snippet", ""),
                })
        except Exception:
            pass

    if not all_results:
        return {"companies": [], "error": "No search results found"}

    # Use Groq to extract top 3 companies
    results_text = json.dumps(all_results[:10])
    try:
        extract_resp = groq_client.chat.completions.create(
            model="llama-3.3-70b-versatile",
            max_tokens=500,
            messages=[
                {
                    "role": "user",
                    "content": (
                        f"ICP: {icp}\n\nSearch results:\n{results_text}\n\n"
                        "Extract the top 3 real B2B companies that match this ICP. "
                        "Return ONLY a JSON array: "
                        '[{"name":"CompanyName","domain":"company.com","reason":"why they match"}]'
                        "\nMax 3 companies. Real companies only."
                    ),
                }
            ],
        )
        raw2 = extract_resp.choices[0].message.content.strip()
        start2 = raw2.find("[")
        end2 = raw2.rfind("]") + 1
        companies = json.loads(raw2[start2:end2]) if start2 != -1 else []
        return {"companies": companies[:3]}
    except Exception as e:
        return {"companies": [], "error": str(e)}


def tool_email_finder(company_domain: str, company_name: str) -> dict:
    """Find decision maker emails via Hunter.io, with Serper fallback."""
    # Clean domain — strip https://, www., trailing slashes
    domain = company_domain.lower().strip()
    domain = domain.replace("https://", "").replace("http://", "").replace("www.", "")
    domain = domain.split("/")[0].strip()

    print(f"[EmailFinder] Searching Hunter.io for domain: '{domain}' (company: {company_name})")

    hunter_emails = []
    hunter_error = None

    # ── Hunter.io attempt ──────────────────────────────────────────────────
    try:
        resp = httpx.get(
            "https://api.hunter.io/v2/domain-search",
            params={
                "domain": domain,
                "api_key": HUNTER_API_KEY,
                "limit": 10,
            },
            timeout=10,  # Reduced from 15s
        )
        data = resp.json()
        print(f"[EmailFinder] Hunter response status: {resp.status_code}, errors: {data.get('errors')}, meta: {data.get('meta')}")

        emails_raw = data.get("data", {}).get("emails", [])
        print(f"[EmailFinder] Hunter raw emails found: {len(emails_raw)}")

        decision_titles = ["cto", "ceo", "vp", "head", "director", "founder", "security", "chief", "president", "manager", "lead"]
        decision_makers = []
        others = []

        for e in emails_raw:
            title = (e.get("position") or "").lower()
            is_dm = any(t in title for t in decision_titles)
            entry = {
                "email": e.get("value", ""),
                "first_name": e.get("first_name", "") or e.get("value", "").split("@")[0].split(".")[0].capitalize(),
                "last_name": e.get("last_name", ""),
                "position": e.get("position", "Unknown"),
                "confidence": e.get("confidence", 0),
                "source": "hunter",
            }
            if is_dm:
                decision_makers.append(entry)
            else:
                others.append(entry)

        decision_makers.sort(key=lambda x: x["confidence"], reverse=True)
        others.sort(key=lambda x: x["confidence"], reverse=True)
        hunter_emails = (decision_makers + others)[:5]

    except Exception as e:
        hunter_error = str(e)
        print(f"[EmailFinder] Hunter.io exception: {e}")

    # ── If Hunter returned emails, return them ─────────────────────────────
    if hunter_emails:
        return {
            "company": company_name,
            "domain": domain,
            "emails": hunter_emails,
            "total_found": len(hunter_emails),
            "source": "hunter",
        }

    # ── Serper fallback: search for public contact/team emails ─────────────
    print(f"[EmailFinder] Hunter returned 0 emails — trying Serper fallback for {company_name}")
    serper_emails = []
    try:
        queries = [
            f'"{domain}" email CEO OR CTO OR VP OR Director OR Founder site:linkedin.com OR site:crunchbase.com',
            f"{company_name} leadership team contact email",
        ]
        for query in queries:
            r = httpx.post(
                "https://google.serper.dev/search",
                headers={"X-API-KEY": SERPER_API_KEY, "Content-Type": "application/json"},
                json={"q": query, "num": 5},
                timeout=10,  # Reduced from 15s
            )
            results = r.json().get("organic", [])
            for item in results:
                snippet = item.get("snippet", "") + " " + item.get("title", "")
                # Extract email-like patterns from snippets
                import re
                found = re.findall(r"[\w.+-]+@[\w-]+\.[\w.]+", snippet)
                for email in found:
                    if domain.split(".")[0] in email or company_name.lower().split()[0] in email:
                        serper_emails.append({
                            "email": email,
                            "first_name": email.split("@")[0].split(".")[0].capitalize(),
                            "last_name": "",
                            "position": "Unknown (found via web)",
                            "confidence": 40,
                            "source": "serper_fallback",
                        })
            if serper_emails:
                break
    except Exception as e:
        print(f"[EmailFinder] Serper fallback error: {e}")

    # Deduplicate serper results
    seen = set()
    unique_serper = []
    for e in serper_emails:
        if e["email"] not in seen:
            seen.add(e["email"])
            unique_serper.append(e)

    all_emails = unique_serper[:5]

    return {
        "company": company_name,
        "domain": domain,
        "emails": all_emails,
        "total_found": len(all_emails),
        "source": "serper_fallback" if all_emails else "none",
        "hunter_error": hunter_error,
        "note": "Hunter.io returned 0 results — likely free tier limit or private domain. Serper fallback used." if not hunter_emails else "",
    }


def tool_signal_harvester(company_name: str) -> dict:
    """Harvest live buyer signals via Serper."""
    signal_queries = {
        "funding": f"{company_name} funding round raised 2024 2025",
        "hiring": f"{company_name} hiring jobs open positions 2024 2025",
        "leadership": f"{company_name} new CTO CEO VP appointed 2024 2025",
    }

    signals = {}
    for signal_type, query in signal_queries.items():
        try:
            resp = httpx.post(
                "https://google.serper.dev/search",
                headers={"X-API-KEY": SERPER_API_KEY, "Content-Type": "application/json"},
                json={"q": query, "num": 3},
                timeout=15,
            )
            data = resp.json()
            organic = data.get("organic", [])
            if organic:
                signals[signal_type] = {
                    "title": organic[0].get("title", ""),
                    "snippet": organic[0].get("snippet", ""),
                    "link": organic[0].get("link", ""),
                }
        except Exception:
            pass

    # Also fetch news
    try:
        news_resp = httpx.post(
            "https://google.serper.dev/news",
            headers={"X-API-KEY": SERPER_API_KEY, "Content-Type": "application/json"},
            json={"q": company_name, "num": 3},
            timeout=15,
        )
        news_data = news_resp.json()
        news_items = news_data.get("news", [])
        if news_items:
            signals["latest_news"] = {
                "title": news_items[0].get("title", ""),
                "snippet": news_items[0].get("snippet", ""),
                "link": news_items[0].get("link", ""),
            }
    except Exception:
        pass

    return {"company": company_name, "signals": signals}


def tool_research_analyst(company_name: str, signals: dict, icp: str) -> dict:
    """Generate 2-paragraph account brief using Groq."""
    signals_text = json.dumps(signals, indent=2)
    try:
        resp = groq_client.chat.completions.create(
            model="llama-3.3-70b-versatile",
            max_tokens=600,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are a B2B sales research analyst. Write concise, insight-driven account briefs "
                        "that connect company signals to sales opportunities."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Company: {company_name}\n"
                        f"ICP Context: {icp}\n"
                        f"Live Signals:\n{signals_text}\n\n"
                        "Write a 2-paragraph Account Brief:\n"
                        "Paragraph 1: Company's current growth signals, priorities, and what they're investing in.\n"
                        "Paragraph 2: How this company aligns with our ICP and their likely pain points we can solve.\n"
                        "Be specific. Reference actual signals. No fluff."
                    ),
                },
            ],
        )
        brief = resp.choices[0].message.content.strip()
        return {"company": company_name, "account_brief": brief}
    except Exception as e:
        return {"company": company_name, "account_brief": f"Research unavailable: {str(e)}"}


def generate_email_preview(
    company_name: str,
    account_brief: str,
    signals: dict,
    icp: str,
    recipient_emails: list,
) -> dict:
    """Generate email preview without sending."""
    signals_text = json.dumps(signals, indent=2)

    try:
        resp = groq_client.chat.completions.create(
            model="llama-3.3-70b-versatile",
            max_tokens=800,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are an expert B2B cold email copywriter. "
                        "Write concise, professional cold emails that reference specific signals. "
                        "Use a generic greeting such as 'Hi there' or 'Hello there' rather than a personal name. "
                        "Never use generic templates. Always connect their situation to a specific value prop."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Write a cold outreach email for:\n"
                        f"Company: {company_name}\n"
                        f"ICP Context: {icp}\n"
                        f"Account Brief: {account_brief}\n"
                        f"Live Signals: {signals_text}\n\n"
                        "Return ONLY valid JSON:\n"
                        '{"subject": "email subject", "body": "full email body with \\n for newlines"}'
                    ),
                },
            ],
        )
        raw = resp.choices[0].message.content.strip()
        start = raw.find("{")
        end = raw.rfind("}") + 1
        parsed = json.loads(raw[start:end])
        return {"subject": parsed.get("subject", ""), "body": parsed.get("body", "")}
    except Exception as e:
        return {
            "subject": f"Quick question about {company_name}'s growth",
            "body": f"Hi there,\n\nI noticed {company_name} has been making some interesting moves.\n\n{account_brief}\n\nWould love to connect.\n\nBest regards",
        }


def tool_outreach_automated_sender(
    company_name: str,
    account_brief: str,
    signals: dict,
    icp: str,
    recipient_emails: list,
) -> dict:
    """Generate and send personalized cold email via Gmail SMTP."""
    preview = generate_email_preview(company_name, account_brief, signals, icp, recipient_emails)
    subject = preview["subject"]
    base_body = preview["body"]

    results = []
    for recipient in recipient_emails:
        if isinstance(recipient, dict):
            to_email = recipient.get("email", "")
        else:
            to_email = str(recipient)

        if not to_email:
            continue

        try:
            msg = MIMEMultipart("alternative")
            msg["Subject"] = subject
            msg["From"] = GMAIL_USER
            msg["To"] = to_email
            msg.attach(MIMEText(base_body, "plain"))

            with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
                server.login(GMAIL_USER, GMAIL_APP_PASSWORD)
                server.sendmail(GMAIL_USER, to_email, msg.as_string())

            results.append({"email": to_email, "status": "sent"})
        except Exception as e:
            results.append({"email": to_email, "status": "failed", "error": str(e)})

    return {
        "company": company_name,
        "subject": subject,
        "body": base_body,
        "results": results,
        "sent_count": sum(1 for r in results if r["status"] == "sent"),
        "failed_count": sum(1 for r in results if r["status"] == "failed"),
    }