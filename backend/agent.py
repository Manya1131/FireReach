import os
import json
import asyncio
from groq import Groq
from dotenv import load_dotenv
from tools import (
    tool_icp_company_finder,
    tool_email_finder,
    tool_signal_harvester,
    tool_research_analyst,
    generate_email_preview,
)

load_dotenv(dotenv_path=os.path.join(os.path.dirname(__file__), '..', '.env'))

GROQ_API_KEY = os.getenv("GROQ_API_KEY")
groq_client = Groq(api_key=GROQ_API_KEY)

SYSTEM_PROMPT = """You are FireReach, a B2B outreach agent.
WORKFLOW:
1) Call tool_icp_company_finder ONCE.
2) For EXACTLY the first 3 companies returned, in order:
   a) Call tool_email_finder
   b) Call tool_signal_harvester
   c) Call tool_research_analyst
3) After research for all 3 companies is done, STOP. Do not call any more tools.

STRICT RULES:
- Call tool_icp_company_finder only once, ever.
- Process MAX 3 companies total. Stop after company #3 is researched.
- Never call the same tool twice for the same company.
- After tool_research_analyst for company #3, output a text summary and stop."""

TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "tool_icp_company_finder",
            "description": "Find matching B2B companies for a given ICP using search.",
            "parameters": {
                "type": "object",
                "properties": {
                    "icp": {"type": "string", "description": "The ideal customer profile description"}
                },
                "required": ["icp"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "tool_email_finder",
            "description": "Find decision maker emails for a company using Hunter.io.",
            "parameters": {
                "type": "object",
                "properties": {
                    "company_domain": {"type": "string", "description": "Company domain e.g. example.com"},
                    "company_name": {"type": "string", "description": "Company name"},
                },
                "required": ["company_domain", "company_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "tool_signal_harvester",
            "description": "Harvest live buyer signals for a company (funding, hiring, news).",
            "parameters": {
                "type": "object",
                "properties": {
                    "company_name": {"type": "string", "description": "Company name to research"}
                },
                "required": ["company_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "tool_research_analyst",
            "description": "Generate personalized account brief using signals and ICP context.",
            "parameters": {
                "type": "object",
                "properties": {
                    "company_name": {"type": "string"},
                    "signals": {"type": "object", "description": "Signals dict from tool_signal_harvester"},
                    "icp": {"type": "string"},
                },
                "required": ["company_name", "signals", "icp"],
            },
        },
    },
]


MAX_COMPANIES = 3
MAX_ITERATIONS = 15
# Slim limits: what we send back to the LLM (small) vs what we log (medium)
LLM_RESULT_CHARS = 300
LOG_RESULT_CHARS = 250


def _slim_result(result: dict, max_chars: int = LLM_RESULT_CHARS) -> str:
    """Trim result to avoid token overflows when sending back to LLM."""
    text = json.dumps(result)
    if len(text) > max_chars:
        text = text[:max_chars] + "...[trimmed]"
    return text


def _slim_signals_for_llm(signals: dict) -> dict:
    """Return only snippet (first 80 chars) per signal type — keeps tool args tiny."""
    slimmed = {}
    for k, v in signals.items():
        if isinstance(v, dict):
            snippet = (v.get("snippet") or v.get("title") or "")[:80]
            slimmed[k] = snippet
        else:
            slimmed[k] = str(v)[:80]
    return slimmed


def _company_index(companies_data: list, name: str) -> int:
    """Return index of company by name (case-insensitive), or -1."""
    name_lower = name.lower()
    for i, c in enumerate(companies_data):
        if c["name"].lower() == name_lower:
            return i
    return -1


async def run_agent(icp: str):
    """
    Async generator that yields SSE-formatted event strings.
    Runs the Groq tool-calling loop and emits events as it goes.
    """
    yield _sse("start", {"message": "FireReach agent starting...", "icp": icp})
    await asyncio.sleep(0)

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"Run full outreach research for this ICP: {icp}\n"
                f"Process exactly {MAX_COMPANIES} companies. "
                "Call tool_icp_company_finder first, then for each company call "
                "tool_email_finder, tool_signal_harvester, tool_research_analyst in order."
            ),
        },
    ]

    companies_data = []       # [{name, domain, emails, signals, brief}]
    tools_called = set()      # dedup guard
    research_done_set = set() # companies with brief complete
    iterations = 0
    groq_400_retries = 0

    while iterations < MAX_ITERATIONS:
        iterations += 1

        # Hard stop: if all MAX_COMPANIES have briefs, we're done
        if len(research_done_set) >= MAX_COMPANIES:
            break

        # Trim history aggressively: system + user + last 8 messages
        if len(messages) > 10:
            messages = messages[:2] + messages[-8:]

        try:
            response = groq_client.chat.completions.create(
                model="llama-3.3-70b-versatile",
                max_tokens=600,
                tools=TOOLS_SCHEMA,
                tool_choice="auto",
                messages=messages,
            )
            groq_400_retries = 0  # reset on success
        except Exception as e:
            err_str = str(e)
            # 400 tool_use_failed — history is corrupt/too long, hard reset to minimal
            if "400" in err_str and groq_400_retries < 2:
                groq_400_retries += 1
                yield _sse("tool_start", {"tool": "recovery", "args": {"attempt": groq_400_retries}})
                # Rebuild minimal history with only what's needed next
                next_company = _get_next_pending_company(companies_data, research_done_set)
                if next_company:
                    messages = _rebuild_messages_for_company(icp, companies_data, next_company)
                else:
                    messages = messages[:2]  # just system + user
                await asyncio.sleep(1)
                continue
            yield _sse("error", {"message": f"Groq API error: {err_str}"})
            break

        choice = response.choices[0]
        msg = choice.message

        # Serialize tool_calls safely for message history
        tool_calls_payload = []
        if msg.tool_calls:
            for tc in msg.tool_calls:
                tool_calls_payload.append({
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                })

        messages.append({
            "role": "assistant",
            "content": msg.content or "",
            "tool_calls": tool_calls_payload if tool_calls_payload else None,
        })

        # No tool calls — agent finished or stalled
        if not msg.tool_calls:
            # If we still have companies pending, nudge the LLM
            next_company = _get_next_pending_company(companies_data, research_done_set)
            if next_company and iterations < MAX_ITERATIONS - 2:
                messages.append({
                    "role": "user",
                    "content": (
                        f"Continue. Now process company: {next_company['name']} "
                        f"(domain: {next_company['domain']}). "
                        "Call tool_email_finder, tool_signal_harvester, tool_research_analyst for it."
                    ),
                })
                continue
            break

        # ── Process tool calls ──────────────────────────────────────────────
        for tool_call in msg.tool_calls:
            fn_name = tool_call.function.name
            try:
                fn_args = json.loads(tool_call.function.arguments)
            except Exception:
                fn_args = {}

            # Deduplicate
            dedup_key = f"{fn_name}:{fn_args.get('company_name','')}{fn_args.get('company_domain','')}"
            if dedup_key in tools_called:
                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": '{"status":"skipped_duplicate"}',
                })
                continue
            tools_called.add(dedup_key)

            # Block calls beyond MAX_COMPANIES (except icp finder)
            if fn_name != "tool_icp_company_finder":
                company_name = fn_args.get("company_name", "")
                idx = _company_index(companies_data, company_name)
                if idx >= MAX_COMPANIES:
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "content": '{"status":"max_companies_reached"}',
                    })
                    continue

            yield _sse("tool_start", {"tool": fn_name, "args": {
                k: v for k, v in fn_args.items() if k != "signals"  # don't log huge signals
            }})
            await asyncio.sleep(0)

            # ── Execute tool ───────────────────────────────────────────────
            result = {}
            try:
                if fn_name == "tool_icp_company_finder":
                    result = tool_icp_company_finder(fn_args.get("icp", icp))
                    for c in result.get("companies", [])[:MAX_COMPANIES]:
                        companies_data.append({
                            "name": c.get("name", ""),
                            "domain": c.get("domain", ""),
                            "reason": c.get("reason", ""),
                            "emails": [],
                            "signals": {},
                            "brief": "",
                        })

                elif fn_name == "tool_email_finder":
                    result = tool_email_finder(
                        fn_args.get("company_domain", ""),
                        fn_args.get("company_name", ""),
                    )
                    cidx = _company_index(companies_data, fn_args.get("company_name", ""))
                    if cidx >= 0:
                        new_emails = result.get("emails", []) or []
                        existing_emails = companies_data[cidx].get("emails", []) or []
                        if new_emails:
                            # Preserve prior valid emails and merge unique new ones
                            seen = {e.get("email", ""): e for e in existing_emails if e.get("email")}
                            merged = list(existing_emails)
                            for email_obj in new_emails:
                                email_addr = email_obj.get("email")
                                if email_addr and email_addr not in seen:
                                    merged.append(email_obj)
                                    seen[email_addr] = email_obj
                            companies_data[cidx]["emails"] = merged
                        else:
                            companies_data[cidx]["emails"] = existing_emails

                elif fn_name == "tool_signal_harvester":
                    result = tool_signal_harvester(fn_args.get("company_name", ""))
                    cidx = _company_index(companies_data, fn_args.get("company_name", ""))
                    if cidx >= 0:
                        companies_data[cidx]["signals"] = result.get("signals", {})

                elif fn_name == "tool_research_analyst":
                    cname = fn_args.get("company_name", "")
                    cidx = _company_index(companies_data, cname)
                    # CRITICAL: always use signals from our memory, NOT from LLM args
                    # (LLM may pass giant signals blob that causes 400)
                    signals_to_use = (
                        companies_data[cidx]["signals"]
                        if cidx >= 0 and companies_data[cidx]["signals"]
                        else fn_args.get("signals", {})
                    )
                    result = tool_research_analyst(cname, signals_to_use, fn_args.get("icp", icp))
                    if cidx >= 0:
                        companies_data[cidx]["brief"] = result.get("account_brief", "")
                        research_done_set.add(cname.lower())
                        yield _sse("research_complete", {
                            "company": cname,
                            "email_count": len(companies_data[cidx]["emails"]),
                        })
                        await asyncio.sleep(0)

            except Exception as e:
                result = {"error": str(e)}

            yield _sse("tool_done", {
                "tool": fn_name,
                "company": fn_args.get("company_name", fn_args.get("icp", "")),
                "summary": _slim_result(result, LOG_RESULT_CHARS),
            })
            await asyncio.sleep(0)

            # Send SLIM result back to LLM — for signal_harvester send only keys, not full content
            if fn_name == "tool_signal_harvester":
                slim_for_llm = json.dumps({
                    "company": fn_args.get("company_name", ""),
                    "signals_found": list(result.get("signals", {}).keys()),
                    "status": "ok",
                })
            else:
                slim_for_llm = _slim_result(result, LLM_RESULT_CHARS)

            messages.append({
                "role": "tool",
                "tool_call_id": tool_call.id,
                "content": slim_for_llm,
            })

    # ── Emit awaiting_approval for each researched company with found emails ───
    companies_with_emails = [c for c in companies_data if c["name"] and c.get("emails")]
    total = len(companies_with_emails)
    for idx, c in enumerate(companies_with_emails):
        preview = {}
        try:
            preview = generate_email_preview(
                c["name"], c["brief"], c["signals"], icp, c["emails"]
            )
        except Exception:
            preview = {"subject": f"Quick question — {c['name']}", "body": "Preview unavailable."}

        yield _sse("awaiting_approval", {
            "index": idx + 1,
            "total": total,
            "company_name": c["name"],
            "domain": c["domain"],
            "recipients": c["emails"],
            "preview": preview,
            "account_brief": c["brief"],
            "signals": c["signals"],
            "icp": icp,
        })
        await asyncio.sleep(0)

    yield _sse("all_done", {
        "message": "Research complete. Awaiting your approvals.",
        "companies": [{"name": c["name"], "domain": c["domain"]} for c in companies_with_emails],
        "companies_full": companies_data,
        "icp": icp,
    })


def _get_next_pending_company(companies_data: list, research_done_set: set):
    """Return the first company that hasn't been fully researched yet."""
    for c in companies_data:
        if c["name"].lower() not in research_done_set:
            return c
    return None


def _rebuild_messages_for_company(icp: str, companies_data: list, company: dict) -> list:
    """Build a fresh minimal message list to resume research for a specific company."""
    done_names = [c["name"] for c in companies_data if c["brief"]]
    pending_name = company["name"]
    pending_domain = company["domain"]
    has_signals = bool(company["signals"])

    if has_signals:
        next_step = f"Call tool_research_analyst for {pending_name} using the signals already collected."
    elif company["emails"] is not None:
        next_step = f"Call tool_signal_harvester for {pending_name}, then tool_research_analyst."
    else:
        next_step = (
            f"Call tool_email_finder for {pending_name} (domain: {pending_domain}), "
            f"then tool_signal_harvester, then tool_research_analyst."
        )

    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"ICP: {icp}\n"
                f"Already researched: {done_names}\n"
                f"Now: {next_step}"
            ),
        },
    ]


def _sse(event_type: str, data: dict) -> str:
    """Format a server-sent event string."""
    payload = json.dumps({"type": event_type, **data})
    return f"data: {payload}\n\n"