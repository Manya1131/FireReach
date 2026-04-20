import os
import sys
import json
import asyncio
from pathlib import Path

# Allow imports from backend folder
sys.path.insert(0, os.path.dirname(__file__))

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, StreamingResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from dotenv import load_dotenv

load_dotenv(dotenv_path=os.path.join(os.path.dirname(__file__), '..', '.env'))

from agent import run_agent
from tools import tool_outreach_automated_sender
from memory import (
    find_similar_campaign,
    save_campaign,
    get_campaign_by_id,
    save_sent_email,
    save_icp_search,
    get_sent_history,
    get_campaigns,
    get_icp_searches,
    delete_history_item,
)

app = FastAPI(title="FireReach", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

FRONTEND_PATH = Path(__file__).parent.parent / "frontend" / "index.html"


# ─── Models ───────────────────────────────────────────────────────────────────

class ICPRequest(BaseModel):
    icp: str


class ConfirmRequest(BaseModel):
    company_name: str
    account_brief: str
    signals: dict
    icp: str
    recipient_emails: list
    campaign_id: str = ""


class ResendRequest(BaseModel):
    campaign_id: str
    icp: str = ""


# ─── Routes ───────────────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def serve_frontend():
    if FRONTEND_PATH.exists():
        return HTMLResponse(content=FRONTEND_PATH.read_text(encoding="utf-8"))
    return HTMLResponse("<h1>FireReach</h1><p>Frontend not found. Check frontend/index.html</p>")


@app.get("/health")
async def health():
    return {"status": "ok", "version": "1.0.0", "service": "FireReach"}


@app.post("/api/check-memory")
async def check_memory(req: ICPRequest):
    """Check MongoDB for 90%+ similar ICP."""
    match = find_similar_campaign(req.icp)
    if match:
        save_icp_search(req.icp, [c.get("name", "") for c in match.get("companies", [])], "memory_match")
        return {"found": True, "match": match}
    return {"found": False}


@app.post("/api/run")
async def run_campaign(req: ICPRequest):
    """Stream SSE agent events and save campaign on completion."""
    companies_collected = []
    icp = req.icp

    async def event_stream():
        nonlocal companies_collected
        campaign_saved = False

        async for event_str in run_agent(icp):
            yield event_str

            # Parse event to track companies and save campaign
            try:
                line = event_str.strip()
                if line.startswith("data: "):
                    data = json.loads(line[6:])
                    if data.get("type") == "all_done":
                        companies_collected = data.get("companies_full", [])
                        if not campaign_saved and companies_collected:
                            campaign_id = save_campaign(icp, companies_collected)
                            campaign_saved = True
                            # Emit updated all_done with campaign_id
                            updated = {**data, "campaign_id": campaign_id}
                            yield f"data: {json.dumps(updated)}\n\n"
                            continue
            except Exception:
                pass

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@app.post("/api/confirm")
async def confirm_send(req: ConfirmRequest):
    """Send approved emails and save to DB."""
    try:
        result = tool_outreach_automated_sender(
            company_name=req.company_name,
            account_brief=req.account_brief,
            signals=req.signals,
            icp=req.icp,
            recipient_emails=req.recipient_emails,
        )

        # Save each sent email
        for r in result.get("results", []):
            save_sent_email(
                campaign_id=req.campaign_id,
                company_name=req.company_name,
                recipient=r.get("email", ""),
                subject=result.get("subject", ""),
                body=result.get("body", ""),
                status=r.get("status", "unknown"),
                icp=req.icp,
            )

        return {"success": True, "result": result}
    except Exception as e:
        return JSONResponse(status_code=500, content={"success": False, "error": str(e)})


@app.post("/api/resend")
async def resend_campaign(req: ResendRequest):
    """Fetch campaign by ID and resend same recipients."""
    campaign = get_campaign_by_id(req.campaign_id)
    if not campaign:
        return JSONResponse(status_code=404, content={"error": "Campaign not found"})

    icp = req.icp or campaign.get("icp", "")
    companies = campaign.get("companies", [])
    results = []

    for company in companies:
        emails = company.get("emails", [])
        if not emails:
            continue

        result = tool_outreach_automated_sender(
            company_name=company.get("name", ""),
            account_brief=company.get("brief", ""),
            signals=company.get("signals", {}),
            icp=icp,
            recipient_emails=emails,
        )

        for r in result.get("results", []):
            save_sent_email(
                campaign_id=req.campaign_id,
                company_name=company.get("name", ""),
                recipient=r.get("email", ""),
                subject=result.get("subject", ""),
                body=result.get("body", ""),
                status=r.get("status", "unknown"),
                icp=icp,
            )

        results.append(result)

    save_icp_search(icp, [c.get("name", "") for c in companies], "resend")
    return {"success": True, "results": results}


@app.get("/api/history/emails")
async def history_emails():
    return {"emails": get_sent_history(100)}


@app.delete("/api/history/emails/{item_id}")
async def delete_history_email(item_id: str):
    success = delete_history_item("sent_emails", item_id)
    return {"success": success}


@app.get("/api/history/campaigns")
async def history_campaigns():
    return {"campaigns": get_campaigns(20)}


@app.delete("/api/history/campaigns/{item_id}")
async def delete_history_campaign(item_id: str):
    success = delete_history_item("campaigns", item_id)
    return {"success": success}


@app.get("/api/history/searches")
async def history_searches():
    return {"searches": get_icp_searches(50)}


@app.delete("/api/history/searches/{item_id}")
async def delete_history_search(item_id: str):
    success = delete_history_item("icp_searches", item_id)
    return {"success": success}


# ─── Entry Point ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
