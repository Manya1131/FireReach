import os
from datetime import datetime
from difflib import SequenceMatcher
from dotenv import load_dotenv

load_dotenv(dotenv_path=os.path.join(os.path.dirname(__file__), '..', '.env'))

MONGO_URI = os.getenv("MONGO_URI", "")

_client = None
_db = None


def _get_db():
    global _client, _db
    if _db is not None:
        return _db
    try:
        import certifi
        from pymongo import MongoClient

        _client = MongoClient(
            MONGO_URI,
            tls=True,
            tlsCAFile=certifi.where(),
            serverSelectionTimeoutMS=10000,
            connectTimeoutMS=10000,
            socketTimeoutMS=10000,
        )
        _db = _client["firereach"]
        # Ping to verify connection
        _client.admin.command("ping")
        print("[Memory] MongoDB connected ✓")
        return _db
    except Exception as e:
        print(f"[Memory] MongoDB connection failed: {e}")
        return None


def find_similar_campaign(icp: str, threshold: float = 0.9):
    """Find a campaign with 90%+ ICP similarity."""
    try:
        db = _get_db()
        if db is None:
            return None
        campaigns = list(db["campaigns"].find({}, {"icp": 1, "companies": 1, "_id": 1}).limit(50))
        for campaign in campaigns:
            similarity = SequenceMatcher(None, icp.lower(), campaign.get("icp", "").lower()).ratio()
            if similarity >= threshold:
                return {
                    "campaign_id": str(campaign["_id"]),
                    "icp": campaign.get("icp", ""),
                    "companies": campaign.get("companies", []),
                    "similarity": round(similarity * 100, 1),
                }
    except Exception as e:
        print(f"[Memory] find_similar_campaign error: {e}")
    return None


def save_campaign(icp: str, companies: list) -> str:
    """Save a campaign run to MongoDB."""
    try:
        db = _get_db()
        if db is None:
            return "no-db"
        doc = {
            "icp": icp,
            "companies": companies,
            "created_at": datetime.utcnow(),
            "company_count": len(companies),
        }
        result = db["campaigns"].insert_one(doc)
        campaign_id = str(result.inserted_id)
        # Also log to icp_searches
        save_icp_search(icp, [c.get("name", "") for c in companies], "new_search")
        return campaign_id
    except Exception as e:
        print(f"[Memory] save_campaign error: {e}")
        return "error"


def get_campaign_by_id(campaign_id: str):
    """Fetch a campaign by its ObjectId."""
    try:
        from bson import ObjectId
        db = _get_db()
        if db is None:
            return None
        doc = db["campaigns"].find_one({"_id": ObjectId(campaign_id)})
        if doc:
            doc["_id"] = str(doc["_id"])
        return doc
    except Exception as e:
        print(f"[Memory] get_campaign_by_id error: {e}")
        return None


def save_sent_email(
    campaign_id: str,
    company_name: str,
    recipient: str,
    subject: str,
    body: str,
    status: str,
    icp: str,
):
    """Save a sent email record."""
    try:
        db = _get_db()
        if db is None:
            return
        db["sent_emails"].insert_one({
            "campaign_id": campaign_id,
            "company_name": company_name,
            "recipient": recipient,
            "subject": subject,
            "body": body,
            "status": status,
            "icp": icp,
            "sent_at": datetime.utcnow(),
        })
    except Exception as e:
        print(f"[Memory] save_sent_email error: {e}")


def save_icp_search(icp: str, companies_found: list, action: str):
    """Log every ICP search action."""
    try:
        db = _get_db()
        if db is None:
            return
        db["icp_searches"].insert_one({
            "icp": icp,
            "companies_found": companies_found,
            "action": action,
            "searched_at": datetime.utcnow(),
        })
    except Exception as e:
        print(f"[Memory] save_icp_search error: {e}")


def get_sent_history(limit: int = 100):
    """Get sent emails newest first."""
    try:
        db = _get_db()
        if db is None:
            return []
        docs = list(db["sent_emails"].find({}).sort("sent_at", -1).limit(limit))
        for d in docs:
            d["_id"] = str(d["_id"])
            if "sent_at" in d:
                d["sent_at"] = d["sent_at"].isoformat()
        return docs
    except Exception as e:
        print(f"[Memory] get_sent_history error: {e}")
        return []


def get_campaigns(limit: int = 20):
    """Get campaigns newest first."""
    try:
        db = _get_db()
        if db is None:
            return []
        docs = list(db["campaigns"].find({}).sort("created_at", -1).limit(limit))
        for d in docs:
            d["_id"] = str(d["_id"])
            if "created_at" in d:
                d["created_at"] = d["created_at"].isoformat()
        return docs
    except Exception as e:
        print(f"[Memory] get_campaigns error: {e}")
        return []


def get_icp_searches(limit: int = 50):
    """Get ICP searches newest first."""
    try:
        db = _get_db()
        if db is None:
            return []
        docs = list(db["icp_searches"].find({}).sort("searched_at", -1).limit(limit))
        for d in docs:
            d["_id"] = str(d["_id"])
            if "searched_at" in d:
                d["searched_at"] = d["searched_at"].isoformat()
        return docs
    except Exception as e:
        print(f"[Memory] get_icp_searches error: {e}")
        return []


def delete_history_item(collection_name: str, item_id: str) -> bool:
    """Delete a history item by its ObjectId."""
    try:
        from bson import ObjectId
        db = _get_db()
        if db is None:
            return False
        result = db[collection_name].delete_one({"_id": ObjectId(item_id)})
        return result.deleted_count == 1
    except Exception as e:
        print(f"[Memory] delete_history_item error: {e}")
        return False
