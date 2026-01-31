from fastapi import FastAPI, Body
from fastapi.middleware.cors import CORSMiddleware
import requests, os
from openai import OpenAI
from dotenv import load_dotenv
import json

# -----------------------
# CONFIGURATION
# -----------------------
load_dotenv() 
app = FastAPI(title="Genie AI Server")

# Allow frontend access (CORS)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # You can restrict to ["http://localhost:5173"]
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Initialize OpenAI client
client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))

# Your MCP Gmail server URL
MCP_BASE_URL = "http://localhost:8000"

# -----------------------
# HELPER FUNCTIONS
# -----------------------

def fetch_recent_emails(limit=5):
    """Fetch recent emails from your MCP Gmail server."""
    try:
        res = requests.get(f"{MCP_BASE_URL}/emails/recent?limit={limit}", timeout=10)
        res.raise_for_status()
        return res.json()
    except Exception as e:
        return {"error": f"Failed to contact MCP server: {e}"}

def ai_interpret_prompt(prompt: str):
    """Interpret user intent using OpenAI GPT — supports date, sender, and unread filters."""
    completion = client.chat.completions.create(
        model="gpt-5",
        messages=[
            {
                "role": "system",
                "content": (
                    "You are an assistant that translates user commands about Gmail emails into structured JSON.\n"
                    "The JSON **must** include keys: `action` and (optional) `parameters`.\n"
                    "Supported actions:\n"
                    "- fetch_emails → recent emails\n"
                    "- fetch_unread_emails → unread emails\n"
                    "- fetch_emails_by_date → emails on a specific date (format: YYYY-MM-DD)\n"
                    "- fetch_emails_by_sender → emails from a particular sender\n"
                    "- fetch_important_emails → important or starred emails\n\n"
                    "Example responses:\n"
                    "{ \"action\": \"fetch_unread_emails\", \"parameters\": { \"limit\": 5 } }\n"
                    "{ \"action\": \"fetch_emails_by_date\", \"parameters\": { \"date\": \"2025-11-06\" } }\n"
                    "{ \"action\": \"fetch_emails_by_sender\", \"parameters\": { \"sender\": \"john@example.com\" } }\n\n"
                    "Output only valid JSON — no text outside JSON."
                ),
            },
            {"role": "user", "content": f"The user said: '{prompt}'. Return only JSON."},
        ],
        response_format={"type": "json_object"},
    )

    try:
        return json.loads(completion.choices[0].message.content)
    except json.JSONDecodeError:
        return {"error": "Failed to parse GPT response as JSON"}

def ai_summarize(data):
    """Summarize emails neatly in a user-friendly Markdown format."""
    completion = client.chat.completions.create(
        model="gpt-5",
        messages=[
            {
                "role": "system",
                "content": (
                    "You are an AI assistant that summarizes email data for users. "
                    "Output should be well-structured and easy to read, in Markdown format. "
                    "Each email should appear as a bullet point with the sender, subject, and summary. "
                    "Use emojis for visual clarity and a friendly tone.\n\n"
                    "Example format:\n"
                    "📧 **From:** John Doe\n"
                    "**Subject:** Project Update\n"
                    "📝 Summary: Discusses next steps for launch.\n"
                    "---\n"
                ),
            },
            {"role": "user", "content": json.dumps(data, indent=2)},
        ],
    )

    return completion.choices[0].message.content

# -----------------------
# API ENDPOINT
# -----------------------

@app.post("/chat")
def chat(prompt: str = Body(..., embed=True)):
    try:
        print(f"🧠 User prompt: {prompt}")
        interpretation = ai_interpret_prompt(prompt)
        print(f"🤖 Plan: {interpretation}")

        action = interpretation.get("action")
        params = interpretation.get("parameters", {})

        # Decide what to do
        if action == "fetch_emails":
            emails = fetch_recent_emails(limit=params.get("limit", 5))
            summary = ai_summarize(emails)
            return {"reply": summary}

        elif action == "fetch_unread_emails":
            emails = requests.get(f"{MCP_BASE_URL}/emails/unread?limit={params.get('limit', 5)}").json()
            summary = ai_summarize(emails)
            return {"reply": summary}

        elif action == "fetch_emails_by_date":
            date = params.get("date")
            res = requests.get(f"{MCP_BASE_URL}/emails/by_date?date={date}").json()
            summary = ai_summarize(res)
            return {"reply": summary}

        elif action == "fetch_emails_by_sender":
            sender = params.get("sender")
            res = requests.get(f"{MCP_BASE_URL}/emails/by_sender?sender={sender}").json()
            summary = ai_summarize(res)
            return {"reply": summary}

        elif action == "fetch_important_emails":
            res = requests.get(f"{MCP_BASE_URL}/emails/important").json()
            summary = ai_summarize(res)
            return {"reply": summary}

        else:
            return {"reply": "Sorry, I couldn’t understand your request."}

    except Exception as e:
        return {"reply": f"⚠️ Error: {str(e)}"}

# -----------------------
# MAIN ENTRY POINT
# -----------------------

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8001)
