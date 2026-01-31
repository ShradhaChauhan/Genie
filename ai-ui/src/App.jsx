import { useCallback, useEffect, useRef, useState } from "react";
import axios from "axios";
import ReactMarkdown from "react-markdown";
import {
  PaperClipIcon,
  PaperAirplaneIcon,
  ChevronDoubleRightIcon,
  ChevronDoubleLeftIcon,
  XMarkIcon,
  SunIcon,
  MoonIcon,
  BellAlertIcon,
  CalendarDaysIcon,
  EnvelopeIcon,
  NewspaperIcon,
  ArrowUturnLeftIcon,
  ArrowRightIcon,
} from "@heroicons/react/24/solid";

// Simple helper to normalise any value into displayable markdown text
function cleanupMessage(value) {
  if (value == null) return "";
  if (typeof value === "string") return value;
  try {
    return "```json\n" + JSON.stringify(value, null, 2) + "\n```";
  } catch {
    return String(value);
  }
}

// Format an array of email objects into a compact markdown list
function formatEmailResponse(list) {
  if (!Array.isArray(list) || list.length === 0) {
    return "No emails found.";
  }

  return list
    .map((mail, index) => {
      const subject = mail.subject || "(no subject)";
      const from = mail.from || "";
      const snippet = mail.snippet || "";
      const id = mail.id || "";
      return (
        `✉️ **Mail ${index + 1}**\n` +
        `**Subject:** ${subject}\n` +
        (from ? `**From:** ${from}\n` : "") +
        (snippet ? `**Snippet:** ${snippet}\n` : "") +
        (id ? `**ID:** \`${id}\`\n` : "") +
        "\n"
      );
    })
    .join("\n");
}

const FUN_FACTS = [
  "The first email was sent by Ray Tomlinson to himself in 1971.",
  "People spend about 28% of their workweek reading and replying to emails.",
  "The @ symbol in email addresses is officially called an 'asperand.'",
  "Gmail launched in 2004 with 1GB of storage, which was massive at the time.",
  "Over 300 billion emails are sent every single day worldwide.",
];

// Format email date for display
function formatEmailDate(dateString) {
  if (!dateString) return "";
  try {
    const date = new Date(dateString);
    if (isNaN(date.getTime())) return dateString; // Return original if invalid
    
    const now = new Date();
    const diffMs = now - date;
    const diffDays = Math.floor(diffMs / (1000 * 60 * 60 * 24));
    
    // If today, show time
    if (diffDays === 0) {
      return date.toLocaleTimeString("en-US", { 
        hour: "numeric", 
        minute: "2-digit",
        hour12: true 
      });
    }
    // If yesterday
    if (diffDays === 1) {
      return "Yesterday";
    }
    // If within a week, show day name
    if (diffDays < 7) {
      return date.toLocaleDateString("en-US", { weekday: "short" });
    }
    // Otherwise show date
    return date.toLocaleDateString("en-US", { 
      month: "short", 
      day: "numeric",
      year: date.getFullYear() !== now.getFullYear() ? "numeric" : undefined
    });
  } catch {
    return dateString;
  }
}

export default function App() {
  // ---------- Theme state ----------
  const [isDarkMode, setIsDarkMode] = useState(() => {
    const saved = localStorage.getItem("theme");
    return saved ? saved === "dark" : false; // default to light mode
  });

  useEffect(() => {
    localStorage.setItem("theme", isDarkMode ? "dark" : "light");
  }, [isDarkMode]);

  const toggleTheme = () => {
    setIsDarkMode((prev) => !prev);
  };

  // ---------- Chat state ----------
  const [messages, setMessages] = useState([
    {
      sender: "ai",
      text: "👋 Hi! I'm AI Genie, your Gmail Assistant. Ask me to fetch unread, important, urgent mails, summarize inbox, draft replies, set reminders, etc.",
    },
  ]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [attachment, setAttachment] = useState(null);
  const bottomRef = useRef(null);
  const [isMailCollapsed, setIsMailCollapsed] = useState(true);

  // ---------- Reminder & meeting persistence helpers ----------
  const getStoredItems = (key) => {
    if (typeof window === "undefined") return [];
    try {
      const raw = localStorage.getItem(key);
      return raw ? JSON.parse(raw) : [];
    } catch {
      return [];
    }
  };

  // ---------- Mail side panel state ----------
  const [mailFilter, setMailFilter] = useState("none"); // unread | important | urgent | smart | recent | none
  const [mailLoading, setMailLoading] = useState(false);
  const [mailList, setMailList] = useState([]);
  const [selectedMail, setSelectedMail] = useState(null);
  const [emailAnalysis, setEmailAnalysis] = useState(null);
  const [analyzing, setAnalyzing] = useState(false);
  const [mailFunFact, setMailFunFact] = useState("");
  const [reminders, setReminders] = useState(() => getStoredItems("genieReminders"));
  const [meetings, setMeetings] = useState(() => getStoredItems("genieMeetings"));
  const [reminderTitle, setReminderTitle] = useState("");
  const [reminderDate, setReminderDate] = useState("");
  const [meetingTitle, setMeetingTitle] = useState("");
  const [meetingDate, setMeetingDate] = useState("");
  const [meetingAttendees, setMeetingAttendees] = useState("");
  const [showReminderPanel, setShowReminderPanel] = useState(false);
  const [showMeetingPanel, setShowMeetingPanel] = useState(false);
  const [showNewsPanel, setShowNewsPanel] = useState(false);
  const [newsArticles, setNewsArticles] = useState({});
  const [newsLoading, setNewsLoading] = useState(false);
  const [selectedNewsCategory, setSelectedNewsCategory] = useState("general");
  
  // ---------- Draft editor state ----------
  const [showDraftEditor, setShowDraftEditor] = useState(false);
  const [draftData, setDraftData] = useState({
    draftId: null,
    to: "",
    subject: "",
    body: "",
    attachments: [],
  });
  const [draftAttachments, setDraftAttachments] = useState([]);
  const [draftSaving, setDraftSaving] = useState(false);
  const [draftSending, setDraftSending] = useState(false);
  const [selectedQuickReplyIndex, setSelectedQuickReplyIndex] = useState(null);
  const [creatingDraft, setCreatingDraft] = useState(false);
  const [replyInfo, setReplyInfo] = useState(null);
  const [draftCc, setDraftCc] = useState("");
  const [draftBcc, setDraftBcc] = useState("");
  const [forwarding, setForwarding] = useState(false);

  // ---------- Resizable layout state (R1 + A + C) ----------
  // chatWidth is percentage of total width for chat pane
  const [chatWidth, setChatWidth] = useState(100);
  const [isResizing, setIsResizing] = useState(false);
  const dragStateRef = useRef(null);

  // Scroll chat to bottom whenever messages change
  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  // Global mouse handlers for drag to resize
  useEffect(() => {
    function handleMouseMove(e) {
      if (!dragStateRef.current) return;
      const { startX, startWidth } = dragStateRef.current;
      const deltaPx = e.clientX - startX;
      const viewportWidth =
        window.innerWidth || document.documentElement.clientWidth;
      const deltaPercent = (deltaPx / viewportWidth) * 100;
      let next = startWidth + deltaPercent;
      if (next < 20) next = 20; // min 20%
      if (next > 80) next = 80; // max 80%
      setChatWidth(next);
    }

    function handleMouseUp() {
      dragStateRef.current = null;
      setIsResizing(false);
    }

    if (isResizing) {
      window.addEventListener("mousemove", handleMouseMove);
      window.addEventListener("mouseup", handleMouseUp);
    }

    return () => {
      window.removeEventListener("mousemove", handleMouseMove);
      window.removeEventListener("mouseup", handleMouseUp);
    };
  }, [isResizing]);

  const toggleMailPanel = () => {
    setIsMailCollapsed((prev) => {
      const next = !prev;
      if (!next && chatWidth < 50) setChatWidth(55); // restore usable width
      return next;
    });
  };

  const showRightPane = mailFilter !== "none" || mailLoading;
  const mailPaneWidth = showRightPane && !isMailCollapsed ? 100 - chatWidth : 0;

  // ---------- API helpers ----------
  const API_BASE = import.meta.env.VITE_API_URL;
  const API_KEY = import.meta.env.VITE_MCP_API_KEY;

  const sendMessage = async () => {
    if (!input.trim() && !attachment) return;

    const userMessage = {
      sender: "user",
      text: input || (attachment ? `📎 ${attachment.name}` : ""),
    };
    setMessages((prev) => [...prev, userMessage]);
    setInput("");
    setLoading(true);

    try {
      const formData = new FormData();
      formData.append("prompt", userMessage.text);
      if (attachment) {
        formData.append("file", attachment);
      }

      const res = await axios.post(`${API_BASE}/chat`, formData, {
        headers: {
          "x-api-key": API_KEY,
          "Content-Type": "multipart/form-data",
        },
      });

      let msgs = [];

      // base reply
      if (res.data.reply) {
        let replyText = res.data.reply;
        if (typeof replyText === "object") {
          // could be an array of mails
          if (Array.isArray(replyText)) {
            replyText = formatEmailResponse(replyText);
          } else {
            replyText = cleanupMessage(replyText);
          }
        }
        msgs.push({ sender: "ai", text: replyText });
      }

      // draft preview support
      if (res.data.preview) {
        const p = res.data.preview;
        const previewText = `### 📝 Draft Preview\n**To:** ${p.to}\n**Subject:** ${p.subject}\n\n${p.body}`;
        msgs.push({ sender: "ai", text: previewText });
      }

      // edited draft preview
      if (res.data.edited_body) {
        const editedPreview = `### ✏️ Draft Updated\n\n${res.data.edited_body}`;
        msgs.push({ sender: "ai", text: editedPreview });
      }

      if (msgs.length === 0) {
        msgs.push({
          sender: "ai",
          text: "I didn’t receive any content back from the server.",
        });
      }

      setMessages((prev) => [...prev, ...msgs]);
    } catch (err) {
      console.error("sendMessage error:", err);
      setMessages((prev) => [
        ...prev,
        { sender: "ai", text: "⚠️ Unable to connect to the backend." },
      ]);
    } finally {
      setLoading(false);
      setAttachment(null);
    }
  };

  const handleKeyDown = (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  };

  // ---------- Mail loader (R1) ----------
  const loadMailPanel = async (type) => {
    if (!API_BASE) return;
    setMailFilter(type);
    setSelectedMail(null);
    const fact = FUN_FACTS[Math.floor(Math.random() * FUN_FACTS.length)];
    setMailFunFact(fact);
    setMailLoading(true);

    try {
      const headers = { "x-api-key": API_KEY || "" };
      let url = "";

      if (type === "unread") url = `${API_BASE}/emails/unread`;
      else if (type === "important") url = `${API_BASE}/emails/important`;
      else if (type === "urgent") url = `${API_BASE}/emails/urgent/reply`;
      else if (type === "smart") url = `${API_BASE}/emails/smart`;
      else if (type === "recent") url = `${API_BASE}/emails/recent`;
      else url = "";

      if (!url) {
        setMailList([]);
        setMailLoading(false);
        return;
      }

      const res = await axios.get(url, { headers });

      let list;
      if (type === "important") list = res.data.important || [];
      else if (type === "urgent") list = res.data.urgent_reply || [];
      else if (type === "smart") list = res.data.smart || [];
      else list = res.data || [];

      setMailList(Array.isArray(list) ? list : []);

      // When mail panel opens for the first time, snap to a balanced layout (C)
      if (!showRightPane && list.length > 0) {
        setChatWidth(55); // ~ 55/45 split
      }
    } catch (err) {
      console.error("loadMailPanel error:", err);
      setMailList([]);
      setMessages((prev) => [
        ...prev,
        { sender: "ai", text: "⚠️ Failed to load emails from Gmail API." },
      ]);
    } finally {
      setMailLoading(false);
      setMailFunFact("");
    }
  };

  useEffect(() => {
    if (!API_BASE) return;
    loadMailPanel("recent");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [API_BASE]);

  const startResize = (e) => {
    if (!showRightPane) return; // no-op if right pane hidden
    dragStateRef.current = { startX: e.clientX, startWidth: chatWidth };
    setIsResizing(true);
  };

  // ---------- Email analysis ----------
  const analyzeEmail = async (messageId) => {
    if (!API_BASE || !messageId) return;
    setAnalyzing(true);
    setEmailAnalysis(null);
    try {
      const headers = { "x-api-key": API_KEY || "" };
      const res = await axios.get(`${API_BASE}/emails/${messageId}/analyze`, { headers });
      setEmailAnalysis(res.data);
    } catch (err) {
      console.error("analyzeEmail error:", err);
    } finally {
      setAnalyzing(false);
    }
  };

  const fetchReplyInfo = async (messageId) => {
    if (!API_BASE || !messageId) return;
    try {
      const headers = { "x-api-key": API_KEY || "" };
      const res = await axios.get(`${API_BASE}/emails/${messageId}/reply-info`, { headers });
      setReplyInfo(res.data);
    } catch (err) {
      console.error("fetchReplyInfo error:", err);
      setReplyInfo(null);
    }
  };

  const handleMailSelect = (mail) => {
    setSelectedMail(mail);
    setSelectedQuickReplyIndex(null); // Reset quick reply selection when selecting a new mail
    if (mail.id) {
      analyzeEmail(mail.id);
      fetchReplyInfo(mail.id);
    }
  };

  const handleReply = async () => {
    if (!selectedMail || !replyInfo || !API_BASE) return;
    
    setDraftSaving(true);
    const originalSubject = selectedMail.subject || "";
    const replySubject = originalSubject.startsWith("Re:") ? originalSubject : `Re: ${originalSubject}`;
    
    try {
      // First, generate AI draft reply
      const headers = { "x-api-key": API_KEY || "" };
      const draftRes = await axios.get(`${API_BASE}/emails/${selectedMail.id}/draft-reply?action=reply`, { headers });
      const draftBody = draftRes.data.draft_body || "";
      
      // Then create the draft with AI-generated content
      const formData = new FormData();
      formData.append("to", replyInfo.reply_to);
      formData.append("subject", replySubject);
      formData.append("body", draftBody);
      
      const res = await axios.post(`${API_BASE}/drafts/create`, formData, {
        headers,
        "Content-Type": "multipart/form-data",
      });
      
      setDraftData({
        draftId: res.data.draft_id,
        to: res.data.to,
        subject: res.data.subject,
        body: res.data.body,
        attachments: res.data.attachments || [],
      });
      setDraftCc("");
      setDraftBcc("");
      setDraftAttachments([]);
      setShowDraftEditor(true);
    } catch (err) {
      console.error("Failed to create reply draft:", err);
      setMessages((prev) => [
        ...prev,
        { sender: "ai", text: "⚠️ Failed to create reply draft. Please try again." },
      ]);
    } finally {
      setDraftSaving(false);
    }
  };

  const handleReplyAll = async () => {
    if (!selectedMail || !replyInfo || !API_BASE) return;
    
    setDraftSaving(true);
    const originalSubject = selectedMail.subject || "";
    const replySubject = originalSubject.startsWith("Re:") ? originalSubject : `Re: ${originalSubject}`;
    
    try {
      // First, generate AI draft reply
      const headers = { "x-api-key": API_KEY || "" };
      const draftRes = await axios.get(`${API_BASE}/emails/${selectedMail.id}/draft-reply?action=reply_all`, { headers });
      const draftBody = draftRes.data.draft_body || "";
      
      // Then create the draft with AI-generated content
      const formData = new FormData();
      formData.append("to", replyInfo.reply_all_to.join(", "));
      formData.append("subject", replySubject);
      formData.append("body", draftBody);
      if (replyInfo.reply_all_cc && replyInfo.reply_all_cc.length > 0) {
        formData.append("cc", replyInfo.reply_all_cc.join(", "));
      }
      
      const res = await axios.post(`${API_BASE}/drafts/create`, formData, {
        headers,
        "Content-Type": "multipart/form-data",
      });
      
      setDraftData({
        draftId: res.data.draft_id,
        to: res.data.to,
        subject: res.data.subject,
        body: res.data.body,
        attachments: res.data.attachments || [],
      });
      setDraftCc(res.data.cc || (replyInfo.reply_all_cc && replyInfo.reply_all_cc.length > 0 ? replyInfo.reply_all_cc.join(", ") : ""));
      setDraftBcc("");
      setDraftAttachments([]);
      setShowDraftEditor(true);
    } catch (err) {
      console.error("Failed to create reply all draft:", err);
      setMessages((prev) => [
        ...prev,
        { sender: "ai", text: "⚠️ Failed to create reply all draft. Please try again." },
      ]);
    } finally {
      setDraftSaving(false);
    }
  };

  const handleForward = async () => {
    if (!selectedMail || !API_BASE) return;
    
    setForwarding(true);
    const originalSubject = selectedMail.subject || "";
    const forwardSubject = originalSubject.startsWith("Fwd:") || originalSubject.startsWith("Fw:") 
      ? originalSubject 
      : `Fwd: ${originalSubject}`;
    
    try {
      // First, generate AI draft forward message
      const headers = { "x-api-key": API_KEY || "" };
      const draftRes = await axios.get(`${API_BASE}/emails/${selectedMail.id}/draft-reply?action=forward`, { headers });
      const draftBody = draftRes.data.draft_body || "";
      
      // Then create the draft with AI-generated content
      const formData = new FormData();
      formData.append("to", "");
      formData.append("subject", forwardSubject);
      formData.append("body", draftBody);
      
      const res = await axios.post(`${API_BASE}/drafts/create`, formData, {
        headers,
        "Content-Type": "multipart/form-data",
      });
      
      setDraftData({
        draftId: res.data.draft_id,
        to: res.data.to,
        subject: res.data.subject,
        body: res.data.body,
        attachments: res.data.attachments || [],
      });
      setDraftCc("");
      setDraftBcc("");
      setDraftAttachments([]);
      setShowDraftEditor(true);
    } catch (err) {
      console.error("Failed to create forward draft:", err);
      setMessages((prev) => [
        ...prev,
        { sender: "ai", text: "⚠️ Failed to create forward draft. Please try again." },
      ]);
    } finally {
      setForwarding(false);
    }
  };

  const handleQuickReply = async (replyText, index) => {
    if (!selectedMail || !API_BASE) return;
    
    // Highlight the selected quick reply
    setSelectedQuickReplyIndex(index);
    setCreatingDraft(true);
    
    // Extract recipient email from the selected mail
    const recipientEmail = selectedMail.from || "";
    // Extract email address from "Name <email@example.com>" format
    const emailMatch = recipientEmail.match(/<([^>]+)>/) || recipientEmail.match(/([\w\.-]+@[\w\.-]+\.\w+)/);
    const toEmail = emailMatch ? emailMatch[1] || emailMatch[0] : recipientEmail;
    
    // Create subject (reply to original subject)
    const originalSubject = selectedMail.subject || "";
    const replySubject = originalSubject.startsWith("Re:") ? originalSubject : `Re: ${originalSubject}`;
    
    // Create draft
    try {
      setDraftSaving(true);
      const formData = new FormData();
      formData.append("to", toEmail);
      formData.append("subject", replySubject);
      formData.append("body", replyText);
      
      const headers = { "x-api-key": API_KEY || "" };
      const res = await axios.post(`${API_BASE}/drafts/create`, formData, {
        headers,
        "Content-Type": "multipart/form-data",
      });
      
      // Open draft editor with the created draft
      setDraftData({
        draftId: res.data.draft_id,
        to: res.data.to,
        subject: res.data.subject,
        body: res.data.body,
        attachments: res.data.attachments || [],
      });
      setDraftAttachments([]);
      setShowDraftEditor(true);
      // Keep the highlight until modal opens, then reset
      setTimeout(() => setSelectedQuickReplyIndex(null), 300);
    } catch (err) {
      console.error("Failed to create draft:", err);
      setMessages((prev) => [
        ...prev,
        { sender: "ai", text: "⚠️ Failed to create draft. Please try again." },
      ]);
      setSelectedQuickReplyIndex(null);
    } finally {
      setDraftSaving(false);
      setCreatingDraft(false);
    }
  };

  // ---------- News fetching ----------
  const fetchNews = async (category = null) => {
    if (!API_BASE) return;
    const cat = category || selectedNewsCategory;
    setNewsLoading(true);
    try {
      const headers = { "x-api-key": API_KEY || "" };
      const res = await axios.get(`${API_BASE}/news?category=${cat}`, { headers });
      setNewsArticles((prev) => ({
        ...prev,
        [cat]: res.data.articles || [],
      }));
    } catch (err) {
      console.error("fetchNews error:", err);
      setNewsArticles((prev) => ({
        ...prev,
        [cat]: [],
      }));
    } finally {
      setNewsLoading(false);
    }
  };

  const handleCategoryChange = (category) => {
    setSelectedNewsCategory(category);
    // Always fetch fresh news when switching categories
    fetchNews(category);
  };

  const pushSystemMessage = useCallback((text) => {
    setMessages((prev) => [...prev, { sender: "ai", text }]);
  }, []);

  useEffect(() => {
    try {
      localStorage.setItem("genieReminders", JSON.stringify(reminders));
    } catch {
      // ignore
    }
  }, [reminders]);

  useEffect(() => {
    try {
      localStorage.setItem("genieMeetings", JSON.stringify(meetings));
    } catch {
      // ignore
    }
  }, [meetings]);

  useEffect(() => {
    let intervalId;
    const checkDueItems = () => {
      const now = Date.now();
      let remindersUpdated = false;
      let meetingsUpdated = false;
      let nextReminders = reminders;
      let nextMeetings = meetings;

      if (reminders.length) {
        nextReminders = reminders.map((item) => {
          if (!item.delivered && new Date(item.datetime).getTime() <= now) {
            remindersUpdated = true;
            pushSystemMessage(`⏰ Reminder: ${item.title} (${new Date(item.datetime).toLocaleString()})`);
            return { ...item, delivered: true };
          }
          return item;
        });
      }

      if (meetings.length) {
        nextMeetings = meetings.map((item) => {
          if (!item.delivered && new Date(item.datetime).getTime() <= now) {
            meetingsUpdated = true;
            const audience = item.attendees ? ` with ${item.attendees}` : "";
            pushSystemMessage(`📅 Meeting reminder: ${item.title}${audience} (${new Date(item.datetime).toLocaleString()})`);
            return { ...item, delivered: true };
          }
          return item;
        });
      }

      if (remindersUpdated) {
        setReminders(nextReminders);
      }

      if (meetingsUpdated) {
        setMeetings(nextMeetings);
      }
    };

    intervalId = setInterval(checkDueItems, 30000);
    checkDueItems();
    return () => clearInterval(intervalId);
  }, [pushSystemMessage, reminders, meetings]);

  const handleAddReminder = (e) => {
    e.preventDefault();
    if (!reminderTitle.trim() || !reminderDate) return;
    setReminders((prev) => [
      ...prev,
      {
        id: crypto.randomUUID ? crypto.randomUUID() : `rem-${Date.now()}`,
        title: reminderTitle.trim(),
        datetime: reminderDate,
        delivered: false,
      },
    ]);
    setReminderTitle("");
    setReminderDate("");
  };

  const handleAddMeeting = (e) => {
    e.preventDefault();
    if (!meetingTitle.trim() || !meetingDate) return;
    setMeetings((prev) => [
      ...prev,
      {
        id: crypto.randomUUID ? crypto.randomUUID() : `meet-${Date.now()}`,
        title: meetingTitle.trim(),
        datetime: meetingDate,
        attendees: meetingAttendees.trim(),
        delivered: false,
      },
    ]);
    setMeetingTitle("");
    setMeetingDate("");
    setMeetingAttendees("");
  };

  const upcomingReminders = reminders
    .filter((r) => !r.delivered)
    .sort((a, b) => new Date(a.datetime) - new Date(b.datetime))
    .slice(0, 3);

  const upcomingMeetings = meetings
    .filter((r) => !r.delivered)
    .sort((a, b) => new Date(a.datetime) - new Date(b.datetime))
    .slice(0, 3);

  // ---------- Render helpers ----------
  const mailHeaderLabel =
    mailFilter === "unread"
      ? "Unread mails"
      : mailFilter === "important"
      ? "Important mails"
      : mailFilter === "urgent"
      ? "Urgent follow‑ups"
      : mailFilter === "smart"
      ? "Smart labels"
      : mailFilter === "recent"
      ? "Recent mails"
      : "Mail viewer – use the header buttons to load emails.";

  return (
    <div className={`flex flex-col h-screen transition-colors ${isDarkMode ? "dark" : ""} ${
      isDarkMode 
        ? "bg-slate-950 text-slate-50" 
        : "bg-gray-50 text-gray-900"
    }`}>
      {/* Top nav */}
      <header className={`flex items-center justify-between px-6 py-4 border-b shadow-sm transition-colors ${
        isDarkMode
          ? "border-slate-800 bg-slate-900/80 backdrop-blur-sm"
          : "border-gray-200 bg-white"
      }`}>
        <div className="flex items-center gap-3">
          <img src="/genie3.png" alt="AI Genie" width={32} height={32} />

          <div className="flex flex-col">
            <span className={`font-semibold text-base ${
              isDarkMode ? "text-slate-50" : "text-gray-900"
            }`}>
              AI Genie – Gmail Assistant
            </span>
            <span className={`text-xs ${
              isDarkMode ? "text-slate-400" : "text-gray-500"
            }`}>
              Chat, read, triage & draft emails with one assistant.
            </span>
          </div>
        </div>

        <div className="flex items-center gap-3 text-xs">
          {["Unread", "Important", "Urgent", "Recent"].map(
            (label) => {
              const key =
                label === "Unread"
                  ? "unread"
                  : label === "Important"
                  ? "important"
                  : label === "Urgent"
                  ? "urgent"
                  : "recent";
              const active = mailFilter === key;
              return (
                <button
                  key={key}
                  onClick={() => loadMailPanel(key)}
                  className={`px-4 py-2 rounded-lg border text-xs font-medium transition ${
                    active
                      ? "bg-blue-600 border-blue-600 text-white shadow-sm"
                      : isDarkMode
                      ? "bg-slate-900 border-slate-700 text-slate-200 hover:bg-slate-800"
                      : "bg-white border-gray-300 text-gray-700 hover:bg-gray-50 hover:border-gray-400"
                  }`}
                >
                  {label}
                </button>
              );
            }
          )}

          {/* Theme Toggle Button */}
          <button
            onClick={toggleTheme}
            className={`h-9 w-9 flex items-center justify-center rounded-lg border transition ${
              isDarkMode
                ? "bg-slate-800 hover:bg-slate-700 border-slate-600"
                : "bg-gray-100 hover:bg-gray-200 border-gray-300"
            }`}
            title={isDarkMode ? "Switch to light mode" : "Switch to dark mode"}
          >
            {isDarkMode ? (
              <SunIcon className="h-4 w-4 text-yellow-400" />
            ) : (
              <MoonIcon className="h-4 w-4 text-gray-600" />
            )}
          </button>

          {/* Collapse / Expand Mail Panel Button */}
          <button
            onClick={() => {
              setShowReminderPanel((prev) => !prev);
              setShowMeetingPanel(false);
              setShowNewsPanel(false);
            }}
            className={`h-9 px-3 flex items-center gap-1 rounded-lg border text-xs font-medium transition ${
              isDarkMode
                ? "bg-slate-800 hover:bg-slate-700 border-slate-600 text-slate-200"
                : "bg-gray-100 hover:bg-gray-200 border-gray-300 text-gray-700"
            }`}
          >
            <BellAlertIcon className="h-4 w-4 text-blue-500" />
            Reminders
          </button>

          <button
            onClick={() => {
              setShowMeetingPanel((prev) => !prev);
              setShowReminderPanel(false);
              setShowNewsPanel(false);
            }}
            className={`h-9 px-3 flex items-center gap-1 rounded-lg border text-xs font-medium transition ${
              isDarkMode
                ? "bg-slate-800 hover:bg-slate-700 border-slate-600 text-slate-200"
                : "bg-gray-100 hover:bg-gray-200 border-gray-300 text-gray-700"
            }`}
          >
            <CalendarDaysIcon className="h-4 w-4 text-purple-500" />
            Meetings
          </button>

          <button
            onClick={() => {
              setShowNewsPanel((prev) => !prev);
              setShowReminderPanel(false);
              setShowMeetingPanel(false);
              if (!showNewsPanel) {
                fetchNews(selectedNewsCategory);
              }
            }}
            className={`h-9 px-3 flex items-center gap-1 rounded-lg border text-xs font-medium transition ${
              isDarkMode
                ? "bg-slate-800 hover:bg-slate-700 border-slate-600 text-slate-200"
                : "bg-gray-100 hover:bg-gray-200 border-gray-300 text-gray-700"
            }`}
          >
            <NewspaperIcon className="h-4 w-4 text-green-500" />
            News
          </button>

          <button
            onClick={toggleMailPanel}
            className={`h-9 w-9 flex items-center justify-center rounded-lg border transition ${
              isDarkMode
                ? "bg-slate-800 hover:bg-slate-700 border-slate-600"
                : "bg-gray-100 hover:bg-gray-200 border-gray-300"
            }`}
            title={
              isMailCollapsed ? "Expand mail panel" : "Collapse mail panel"
            }
          >
            {isMailCollapsed ? (
              <ChevronDoubleLeftIcon className={`h-4 w-4 ${
                isDarkMode ? "text-slate-200" : "text-gray-600"
              }`} />
            ) : (
              <ChevronDoubleRightIcon className={`h-4 w-4 ${
                isDarkMode ? "text-slate-200" : "text-gray-600"
              }`} />
            )}
          </button>
        </div>
      </header>
      {(showReminderPanel || showMeetingPanel || showNewsPanel || showDraftEditor) && (
        <div className="relative">
          <div
            className="fixed inset-0 z-10"
            onClick={() => {
              setShowReminderPanel(false);
              setShowMeetingPanel(false);
              setShowNewsPanel(false);
              setShowDraftEditor(false);
              setSelectedQuickReplyIndex(null);
            }}
          />
          <div
            className={`absolute right-6 z-20 mt-3 w-full max-w-md rounded-2xl border shadow-2xl p-5 ${
              isDarkMode ? "bg-slate-950 border-slate-800" : "bg-white border-gray-200"
            }`}
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between mb-4">
              <h3 className={`text-sm font-semibold ${
                isDarkMode ? "text-slate-200" : "text-gray-800"
              }`}>
                {showReminderPanel ? "Reminders" : showMeetingPanel ? "Schedule Meeting" : showNewsPanel ? "News" : "Draft Email"}
              </h3>
              <button
                onClick={() => {
                  setShowReminderPanel(false);
                  setShowMeetingPanel(false);
                  setShowNewsPanel(false);
                  setShowDraftEditor(false);
                  setSelectedQuickReplyIndex(null);
                }}
                className="text-xs text-gray-500 hover:text-gray-800"
              >
                Close
              </button>
            </div>

            {showReminderPanel && (
              <>
                <form onSubmit={handleAddReminder} className="space-y-2 mb-4">
                  <input
                    type="text"
                    value={reminderTitle}
                    onChange={(e) => setReminderTitle(e.target.value)}
                    placeholder="Task"
                    className={`w-full rounded-lg border px-3 py-2 text-sm transition ${
                      isDarkMode
                        ? "bg-slate-900 border-slate-700 text-slate-100"
                        : "bg-white border-gray-300 text-gray-900"
                    }`}
                  />
                  <input
                    type="datetime-local"
                    value={reminderDate}
                    onChange={(e) => setReminderDate(e.target.value)}
                    className={`w-full rounded-lg border px-3 py-2 text-sm transition ${
                      isDarkMode
                        ? "bg-slate-900 border-slate-700 text-slate-100"
                        : "bg-white border-gray-300 text-gray-900"
                    }`}
                  />
                  <button
                    type="submit"
                    className="w-full rounded-lg bg-blue-600 text-white text-sm font-medium py-2 hover:bg-blue-700 transition"
                  >
                    Add Reminder
                  </button>
                </form>
                <div className="space-y-2 max-h-48 overflow-y-auto pr-1">
                  {upcomingReminders.length === 0 && (
                    <p className={`text-xs ${isDarkMode ? "text-slate-500" : "text-gray-500"}`}>
                      No upcoming reminders.
                    </p>
                  )}
                  {upcomingReminders.map((item) => (
                    <div
                      key={item.id}
                      className={`rounded-lg px-3 py-2 border text-xs ${
                        isDarkMode ? "border-slate-800 text-slate-200" : "border-gray-200 text-gray-700"
                      }`}
                    >
                      <div className="font-medium">{item.title}</div>
                      <div className="text-[11px] opacity-80">
                        {new Date(item.datetime).toLocaleString()}
                      </div>
                    </div>
                  ))}
                </div>
              </>
            )}

            {showMeetingPanel && (
              <>
                <form onSubmit={handleAddMeeting} className="space-y-2 mb-4">
                  <input
                    type="text"
                    value={meetingTitle}
                    onChange={(e) => setMeetingTitle(e.target.value)}
                    placeholder="Meeting topic"
                    className={`w-full rounded-lg border px-3 py-2 text-sm transition ${
                      isDarkMode
                        ? "bg-slate-900 border-slate-700 text-slate-100"
                        : "bg-white border-gray-300 text-gray-900"
                    }`}
                  />
                  <input
                    type="datetime-local"
                    value={meetingDate}
                    onChange={(e) => setMeetingDate(e.target.value)}
                    className={`w-full rounded-lg border px-3 py-2 text-sm transition ${
                      isDarkMode
                        ? "bg-slate-900 border-slate-700 text-slate-100"
                        : "bg-white border-gray-300 text-gray-900"
                    }`}
                  />
                  <input
                    type="text"
                    value={meetingAttendees}
                    onChange={(e) => setMeetingAttendees(e.target.value)}
                    placeholder="Attendees (optional)"
                    className={`w-full rounded-lg border px-3 py-2 text-sm transition ${
                      isDarkMode
                        ? "bg-slate-900 border-slate-700 text-slate-100"
                        : "bg-white border-gray-300 text-gray-900"
                    }`}
                  />
                  <button
                    type="submit"
                    className="w-full rounded-lg bg-purple-600 text-white text-sm font-medium py-2 hover:bg-purple-700 transition"
                  >
                    Schedule Meeting
                  </button>
                </form>
                <div className="space-y-2 max-h-48 overflow-y-auto pr-1">
                  {upcomingMeetings.length === 0 && (
                    <p className={`text-xs ${isDarkMode ? "text-slate-500" : "text-gray-500"}`}>
                      No upcoming meetings.
                    </p>
                  )}
                  {upcomingMeetings.map((item) => (
                    <div
                      key={item.id}
                      className={`rounded-lg px-3 py-2 border text-xs ${
                        isDarkMode ? "border-slate-800 text-slate-200" : "border-gray-200 text-gray-700"
                      }`}
                    >
                      <div className="font-medium">{item.title}</div>
                      <div className="text-[11px] opacity-80">
                        {new Date(item.datetime).toLocaleString()}
                      </div>
                      {item.attendees && (
                        <div className="text-[11px] opacity-80">With: {item.attendees}</div>
                      )}
                    </div>
                  ))}
                </div>
              </>
            )}

            {showNewsPanel && (
              <>
                {/* Header */}
                <div className="flex items-center justify-between mb-6">
                  <div className="flex items-center gap-2">
                    <NewspaperIcon className={`h-5 w-5 ${
                      isDarkMode ? "text-green-400" : "text-green-600"
                    }`} />
                    <h3 className={`text-base font-bold ${
                      isDarkMode ? "text-slate-100" : "text-gray-900"
                    }`}>
                      News
                    </h3>
                  </div>
                  <button
                    onClick={() => fetchNews()}
                    disabled={newsLoading}
                    className={`px-3 py-1.5 rounded-lg text-xs font-medium transition flex items-center gap-1.5 ${
                      isDarkMode
                        ? "bg-slate-800 border border-slate-700 text-slate-200 hover:bg-slate-700 disabled:opacity-50"
                        : "bg-white border border-gray-300 text-gray-700 hover:bg-gray-50 disabled:opacity-50"
                    }`}
                  >
                    {newsLoading ? (
                      <>
                        <div className={`h-3 w-3 rounded-full border-2 border-t-transparent animate-spin ${
                          isDarkMode ? "border-slate-400" : "border-gray-500"
                        }`} />
                        Loading...
                      </>
                    ) : (
                      "Refresh"
                    )}
                  </button>
                </div>
                
                {/* Category Tabs */}
                <div className="mb-6">
                  <div className="flex gap-2 overflow-x-auto pb-2 scrollbar-hide">
                    {[
                      { id: "general", label: "General" },
                      { id: "business", label: "Business" },
                      { id: "technology", label: "Tech" },
                      { id: "stock", label: "Stock Market" },
                      { id: "sports", label: "Sports" },
                      { id: "entertainment", label: "Entertainment" },
                    ].map((cat) => (
                      <button
                        key={cat.id}
                        onClick={() => handleCategoryChange(cat.id)}
                        className={`px-4 py-2 rounded-lg text-xs font-semibold whitespace-nowrap transition-all duration-200 ${
                          selectedNewsCategory === cat.id
                            ? isDarkMode
                              ? "bg-blue-600 text-white shadow-lg shadow-blue-600/30"
                              : "bg-blue-600 text-white shadow-lg shadow-blue-600/20"
                            : isDarkMode
                            ? "bg-slate-800/50 text-slate-300 hover:bg-slate-800 hover:text-slate-100"
                            : "bg-gray-100 text-gray-700 hover:bg-gray-200 hover:text-gray-900"
                        }`}
                      >
                        {cat.label}
                      </button>
                    ))}
                  </div>
                </div>

                {/* News Articles */}
                <div className="space-y-3 max-h-[calc(100vh-320px)] overflow-y-auto pr-2">
                  {newsLoading && (!newsArticles[selectedNewsCategory] || newsArticles[selectedNewsCategory].length === 0) && (
                    <div className={`flex flex-col items-center justify-center py-12 ${
                      isDarkMode ? "text-slate-400" : "text-gray-500"
                    }`}>
                      <div className={`h-8 w-8 rounded-full border-2 border-t-transparent animate-spin mb-3 ${
                        isDarkMode ? "border-blue-400" : "border-blue-500"
                      }`} />
                      <p className="text-sm">Loading news...</p>
                    </div>
                  )}
                  {!newsLoading && (!newsArticles[selectedNewsCategory] || newsArticles[selectedNewsCategory].length === 0) && (
                    <div className={`flex flex-col items-center justify-center py-12 ${
                      isDarkMode ? "text-slate-400" : "text-gray-500"
                    }`}>
                      <NewspaperIcon className={`h-12 w-12 mb-3 opacity-50 ${
                        isDarkMode ? "text-slate-500" : "text-gray-400"
                      }`} />
                      <p className="text-sm font-medium">No news available</p>
                      <p className="text-xs mt-1 opacity-75">Try refreshing or selecting another category</p>
                    </div>
                  )}
                  {newsArticles[selectedNewsCategory]?.map((article, idx) => (
                    <a
                      key={idx}
                      href={article.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className={`group block rounded-xl border p-4 transition-all duration-200 ${
                        isDarkMode
                          ? "border-slate-800 bg-slate-800/50 hover:bg-slate-800 hover:border-slate-700 hover:shadow-lg hover:shadow-slate-900/50"
                          : "border-gray-200 bg-white hover:bg-gray-50 hover:border-gray-300 hover:shadow-lg hover:shadow-gray-200/50"
                      }`}
                    >
                      <div className={`text-sm font-bold mb-2 line-clamp-2 leading-snug group-hover:underline transition ${
                        isDarkMode ? "text-slate-100 group-hover:text-blue-300" : "text-gray-900 group-hover:text-blue-600"
                      }`}>
                        {article.title}
                      </div>
                      {article.description && (
                        <div className={`text-xs mb-3 line-clamp-2 leading-relaxed ${
                          isDarkMode ? "text-slate-400" : "text-gray-600"
                        }`}>
                          {article.description}
                        </div>
                      )}
                      <div className={`flex items-center justify-between pt-2 border-t ${
                        isDarkMode ? "border-slate-700" : "border-gray-200"
                      }`}>
                        {article.source && (
                          <div className="flex items-center gap-1.5">
                            <div className={`h-1.5 w-1.5 rounded-full ${
                              isDarkMode ? "bg-blue-400" : "bg-blue-500"
                            }`} />
                            <span className={`text-xs font-medium ${
                              isDarkMode ? "text-slate-400" : "text-gray-500"
                            }`}>
                              {article.source}
                            </span>
                          </div>
                        )}
                        {article.publishedAt && (
                          <span className={`text-xs ${
                            isDarkMode ? "text-slate-500" : "text-gray-400"
                          }`}>
                            {new Date(article.publishedAt).toLocaleDateString('en-US', { 
                              month: 'short', 
                              day: 'numeric', 
                              year: 'numeric' 
                            })}
                          </span>
                        )}
                      </div>
                    </a>
                  ))}
                </div>
              </>
            )}

            {showDraftEditor && (
              <>
                <form
                  onSubmit={async (e) => {
                    e.preventDefault();
                    if (!draftData.draftId || !API_BASE) return;
                    
                    try {
                      setDraftSaving(true);
                      const formData = new FormData();
                      formData.append("to", draftData.to);
                      formData.append("subject", draftData.subject);
                      formData.append("body", draftData.body);
                      if (draftCc) {
                        formData.append("cc", draftCc);
                      }
                      if (draftBcc) {
                        formData.append("bcc", draftBcc);
                      }
                      
                      // Add attachments
                      draftAttachments.forEach((file) => {
                        formData.append("files", file);
                      });
                      
                      const headers = { "x-api-key": API_KEY || "" };
                      await axios.put(`${API_BASE}/drafts/${draftData.draftId}/update`, formData, {
                        headers,
                        "Content-Type": "multipart/form-data",
                      });
                      
                      setMessages((prev) => [
                        ...prev,
                        { sender: "ai", text: "✅ Draft saved successfully!" },
                      ]);
                    } catch (err) {
                      console.error("Failed to save draft:", err);
                      setMessages((prev) => [
                        ...prev,
                        { sender: "ai", text: "⚠️ Failed to save draft. Please try again." },
                      ]);
                    } finally {
                      setDraftSaving(false);
                    }
                  }}
                  className="space-y-4"
                >
                  <div>
                    <label className={`block text-xs font-medium mb-1.5 ${
                      isDarkMode ? "text-slate-300" : "text-gray-700"
                    }`}>
                      To
                    </label>
                    <input
                      type="email"
                      value={draftData.to}
                      onChange={(e) => setDraftData({ ...draftData, to: e.target.value })}
                      required
                      className={`w-full rounded-lg border px-3 py-2 text-sm transition ${
                        isDarkMode
                          ? "bg-slate-900 border-slate-700 text-slate-100"
                          : "bg-white border-gray-300 text-gray-900"
                      }`}
                      placeholder="recipient@example.com"
                    />
                  </div>
                  
                  <div>
                    <label className={`block text-xs font-medium mb-1.5 ${
                      isDarkMode ? "text-slate-300" : "text-gray-700"
                    }`}>
                      Subject
                    </label>
                    <input
                      type="text"
                      value={draftData.subject}
                      onChange={(e) => setDraftData({ ...draftData, subject: e.target.value })}
                      required
                      className={`w-full rounded-lg border px-3 py-2 text-sm transition ${
                        isDarkMode
                          ? "bg-slate-900 border-slate-700 text-slate-100"
                          : "bg-white border-gray-300 text-gray-900"
                      }`}
                      placeholder="Email subject"
                    />
                  </div>
                  
                  <div>
                    <label className={`block text-xs font-medium mb-1.5 ${
                      isDarkMode ? "text-slate-300" : "text-gray-700"
                    }`}>
                      Body
                    </label>
                    <textarea
                      value={draftData.body}
                      onChange={(e) => setDraftData({ ...draftData, body: e.target.value })}
                      required
                      rows={8}
                      className={`w-full rounded-lg border px-3 py-2 text-sm transition resize-none ${
                        isDarkMode
                          ? "bg-slate-900 border-slate-700 text-slate-100"
                          : "bg-white border-gray-300 text-gray-900"
                      }`}
                      placeholder="Email body"
                    />
                  </div>
                  
                  <div>
                    <label className={`block text-xs font-medium mb-1.5 ${
                      isDarkMode ? "text-slate-300" : "text-gray-700"
                    }`}>
                      Cc (optional)
                    </label>
                    <input
                      type="text"
                      value={draftCc}
                      onChange={(e) => setDraftCc(e.target.value)}
                      className={`w-full rounded-lg border px-3 py-2 text-sm transition ${
                        isDarkMode
                          ? "bg-slate-900 border-slate-700 text-slate-100"
                          : "bg-white border-gray-300 text-gray-900"
                      }`}
                      placeholder="cc@example.com"
                    />
                  </div>
                  
                  <div>
                    <label className={`block text-xs font-medium mb-1.5 ${
                      isDarkMode ? "text-slate-300" : "text-gray-700"
                    }`}>
                      Bcc (optional)
                    </label>
                    <input
                      type="text"
                      value={draftBcc}
                      onChange={(e) => setDraftBcc(e.target.value)}
                      className={`w-full rounded-lg border px-3 py-2 text-sm transition ${
                        isDarkMode
                          ? "bg-slate-900 border-slate-700 text-slate-100"
                          : "bg-white border-gray-300 text-gray-900"
                      }`}
                      placeholder="bcc@example.com"
                    />
                  </div>
                  
                  <div>
                    <label className={`block text-xs font-medium mb-1.5 ${
                      isDarkMode ? "text-slate-300" : "text-gray-700"
                    }`}>
                      Attachments
                    </label>
                    <input
                      type="file"
                      multiple
                      onChange={(e) => {
                        const files = Array.from(e.target.files || []);
                        setDraftAttachments((prev) => [...prev, ...files]);
                      }}
                      className={`w-full rounded-lg border px-3 py-2 text-sm transition ${
                        isDarkMode
                          ? "bg-slate-900 border-slate-700 text-slate-100"
                          : "bg-white border-gray-300 text-gray-900"
                      }`}
                    />
                    {draftAttachments.length > 0 && (
                      <div className="mt-2 space-y-1">
                        {draftAttachments.map((file, idx) => (
                          <div
                            key={idx}
                            className={`flex items-center justify-between px-2 py-1 rounded text-xs ${
                              isDarkMode ? "bg-slate-800 text-slate-200" : "bg-gray-100 text-gray-700"
                            }`}
                          >
                            <span className="truncate flex-1">{file.name}</span>
                            <button
                              type="button"
                              onClick={() => {
                                setDraftAttachments((prev) => prev.filter((_, i) => i !== idx));
                              }}
                              className="ml-2 text-red-500 hover:text-red-600"
                            >
                              <XMarkIcon className="h-4 w-4" />
                            </button>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                  
                  <div className="flex gap-2">
                    <button
                      type="submit"
                      disabled={draftSaving}
                      className="flex-1 rounded-lg bg-blue-600 text-white text-sm font-medium py-2 hover:bg-blue-700 transition disabled:opacity-50"
                    >
                      {draftSaving ? "Saving..." : "Save Draft"}
                    </button>
                    <button
                      type="button"
                      onClick={async () => {
                        if (!draftData.draftId || !API_BASE) return;
                        
                        // First save the draft
                        try {
                          setDraftSaving(true);
                          const formData = new FormData();
                          formData.append("to", draftData.to);
                          formData.append("subject", draftData.subject);
                          formData.append("body", draftData.body);
                          if (draftCc) {
                            formData.append("cc", draftCc);
                          }
                          if (draftBcc) {
                            formData.append("bcc", draftBcc);
                          }
                          
                          draftAttachments.forEach((file) => {
                            formData.append("files", file);
                          });
                          
                          const headers = { "x-api-key": API_KEY || "" };
                          await axios.put(`${API_BASE}/drafts/${draftData.draftId}/update`, formData, {
                            headers,
                            "Content-Type": "multipart/form-data",
                          });
                        } catch (err) {
                          console.error("Failed to save draft before sending:", err);
                          setMessages((prev) => [
                            ...prev,
                            { sender: "ai", text: "⚠️ Failed to save draft before sending." },
                          ]);
                          setDraftSaving(false);
                          return;
                        } finally {
                          setDraftSaving(false);
                        }
                        
                        // Then send it
                        try {
                          setDraftSending(true);
                          const headers = { "x-api-key": API_KEY || "" };
                          await axios.post(
                            `${API_BASE}/drafts/${draftData.draftId}/send?confirm=true`,
                            {},
                            { headers }
                          );
                          
                          setMessages((prev) => [
                            ...prev,
                            { sender: "ai", text: `✅ Email sent to ${draftData.to}!` },
                          ]);
                          setShowDraftEditor(false);
                          setDraftData({ draftId: null, to: "", subject: "", body: "", attachments: [] });
                          setDraftAttachments([]);
                          setDraftCc("");
                          setDraftBcc("");
                          setSelectedQuickReplyIndex(null);
                        } catch (err) {
                          console.error("Failed to send draft:", err);
                          setMessages((prev) => [
                            ...prev,
                            { sender: "ai", text: "⚠️ Failed to send email. Please try again." },
                          ]);
                        } finally {
                          setDraftSending(false);
                        }
                      }}
                      disabled={draftSaving || draftSending}
                      className="flex-1 rounded-lg bg-green-600 text-white text-sm font-medium py-2 hover:bg-green-700 transition disabled:opacity-50"
                    >
                      {draftSending ? "Sending..." : "Send"}
                    </button>
                  </div>
                </form>
              </>
            )}
          </div>
        </div>
      )}

      {/* Main content: chat + mails */}
      <div className="flex-1 flex overflow-hidden">
        {/* Chat pane */}
        <section
          className={`h-full flex flex-col border-r transition-colors ${
            isDarkMode ? "border-slate-800 bg-slate-950" : "border-gray-200 bg-white"
          }`}
          style={{
            width: !showRightPane || isMailCollapsed ? "100%" : `${chatWidth}%`,
            minWidth: "260px",
            transition: isResizing ? "none" : "width 0.2s ease",
          }}
        >
          {/* Chat messages */}
          <main className="flex-1 overflow-y-auto mail-scroll p-6 space-y-5">
            <div className="max-w-3xl mx-auto space-y-5">
              {messages.map((msg, idx) => (
                <div
                  key={idx}
                  className={`flex ${
                    msg.sender === "user" ? "justify-end" : "justify-start"
                  }`}
                >
                  <div
                    className={`max-w-[80%] px-5 py-3.5 rounded-2xl text-sm md:text-base shadow-sm ${
                      msg.sender === "user"
                        ? "bg-blue-600 text-white rounded-br-none"
                        : isDarkMode
                        ? "bg-slate-800 text-slate-50 rounded-bl-none"
                        : "bg-gray-100 text-gray-900 rounded-bl-none"
                    }`}
                  >
                    <ReactMarkdown>{msg.text}</ReactMarkdown>
                  </div>
                </div>
              ))}

              {loading && (
                <div className={`flex justify-start space-x-2 pl-3 ${
                  isDarkMode ? "text-slate-400" : "text-gray-400"
                }`}>
                  <div className="animate-bounce">•</div>
                  <div className="animate-bounce delay-150">•</div>
                  <div className="animate-bounce delay-300">•</div>
                </div>
              )}

              <div ref={bottomRef} />
            </div>
          </main>

          {/* Chat input */}
          <footer className={`border-t px-6 py-4 transition-colors ${
            isDarkMode ? "border-slate-800 bg-slate-900" : "border-gray-200 bg-white"
          }`}>
            <div className="max-w-3xl mx-auto flex items-center gap-3">
              {/* Attachment */}
              <label className={`h-11 w-11 rounded-xl flex items-center justify-center cursor-pointer transition border ${
                isDarkMode
                  ? "bg-slate-800 hover:bg-slate-700 border-slate-600"
                  : "bg-gray-100 hover:bg-gray-200 border-gray-300"
              }`}>
                <PaperClipIcon className={`h-5 w-5 ${
                  isDarkMode ? "text-slate-200" : "text-gray-600"
                }`} />
                <input
                  type="file"
                  className="hidden"
                  onChange={(e) => setAttachment(e.target.files?.[0] || null)}
                />
              </label>

              {/* Chat Input */}
              <textarea
                className={`flex-1 resize-none rounded-2xl px-5 py-3 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500 border transition-colors ${
                  isDarkMode
                    ? "bg-slate-900 focus:bg-slate-800 placeholder-slate-500 border-slate-800 text-slate-50"
                    : "bg-gray-50 focus:bg-white placeholder-gray-400 border-gray-300 text-gray-900"
                }`}
                rows={1}
                placeholder="Ask your Gmail assistant..."
                value={input}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={handleKeyDown}
              />

              {/* Send */}
              <button
                onClick={sendMessage}
                disabled={loading}
                className="h-11 w-11 rounded-xl bg-blue-600 hover:bg-blue-700 disabled:opacity-40 flex items-center justify-center shadow-sm transition"
                title="Send message"
              >
                <PaperAirplaneIcon className="h-5 w-5 text-white -rotate-45" />
              </button>
            </div>

            {/* Attachment Preview */}
            {attachment && (
              <div className={`max-w-3xl mx-auto mt-3 flex items-center gap-2 text-xs ${
                isDarkMode ? "text-slate-400" : "text-gray-600"
              }`}>
                <span className={`px-3 py-1.5 rounded-lg border flex items-center gap-1.5 ${
                  isDarkMode
                    ? "bg-slate-800 border-slate-700"
                    : "bg-gray-100 border-gray-300"
                }`}>
                  <PaperClipIcon className={`h-4 w-4 ${
                    isDarkMode ? "text-slate-400" : "text-gray-500"
                  }`} />
                  {attachment.name}
                </span>
                <button
                  onClick={() => setAttachment(null)}
                  className={isDarkMode ? "hover:text-slate-200 text-slate-400" : "hover:text-gray-800 text-gray-500"}
                >
                  <XMarkIcon className="h-4 w-4" />
                </button>
              </div>
            )}
          </footer>
        </section>

        {/* Divider + Mail pane */}
        {showRightPane && !isMailCollapsed && (
          <>
            {/* Resizer bar (A) */}
            <div
              className={`w-[3px] cursor-col-resize transition ${
                isDarkMode
                  ? "bg-slate-800 hover:bg-slate-500"
                  : "bg-gray-200 hover:bg-blue-400"
              }`}
              onMouseDown={startResize}
            />

            {/* Mail pane */}
            <section
              className={`h-full flex flex-col transition-colors ${
                isDarkMode ? "bg-slate-950" : "bg-white"
              }`}
              style={{
                width: `${mailPaneWidth}%`,
                minWidth: "280px",
                transition: isResizing ? "none" : "width 0.2s ease",
              }}
            >
              <div className={`border-b px-4 py-3 flex items-center justify-between text-sm font-medium transition-colors ${
                isDarkMode
                  ? "border-slate-800 text-slate-300 bg-slate-900/70"
                  : "border-gray-200 text-gray-700 bg-gray-50"
              }`}>
                <span>{mailHeaderLabel}</span>
                {mailLoading && (
                  <span className="flex items-center gap-2 text-blue-600">
                    <span className="h-2 w-2 rounded-full bg-blue-500 animate-ping" />
                    <span className="text-xs">Fetching mails…</span>
                  </span>
                )}
              </div>

              {/* Mail list + viewer (viewer hidden until a mail is clicked – option A) */}
              <div className="flex-1 flex overflow-hidden min-w-0">
                {/* List */}
                <div className={`relative h-full transition-all duration-200 min-w-0 ${
                  selectedMail && showRightPane && !isMailCollapsed ? "w-1/2" : "flex-1"
                }`}>
                  <div
                    className={`h-full overflow-y-auto overflow-x-hidden mail-scroll ${
                      selectedMail && showRightPane && !isMailCollapsed
                        ? isDarkMode
                          ? "border-r border-slate-800"
                          : "border-r border-gray-200"
                        : ""
                    }`}
                  >
                    {mailLoading && mailList.length === 0 && (
                      <div className={`p-6 text-center ${
                        isDarkMode ? "text-slate-400" : "text-gray-500"
                      }`}>
                        Loading mails…
                      </div>
                    )}

                    {!mailLoading && mailList.length === 0 && (
                      <div className={`p-6 text-center ${
                        isDarkMode ? "text-slate-500" : "text-gray-400"
                      }`}>
                        No mails loaded yet.
                      </div>
                    )}

                    <div className="p-4 space-y-3">
                      {mailList.map((mail, idx) => (
                        <button
                          key={mail.id || idx}
                          onClick={() => handleMailSelect(mail)}
                          className={`w-full text-left px-4 py-3 rounded-xl border transition shadow-sm min-w-0 ${
                            isDarkMode
                              ? `bg-slate-900/40 border-slate-800 hover:bg-slate-900/70 ${
                                  selectedMail && selectedMail.id === mail.id
                                    ? "ring-2 ring-blue-500 border-blue-500"
                                    : ""
                                }`
                              : `bg-white border-gray-200 hover:bg-gray-50 ${
                                  selectedMail && selectedMail.id === mail.id
                                    ? "ring-2 ring-blue-500 border-blue-200"
                                    : ""
                                }`
                          }`}
                        >
                          <div className="flex items-start justify-between gap-3 mb-2 min-w-0">
                            <span
                              className={`font-semibold text-sm md:text-[15px] flex-1 min-w-0 truncate ${
                              selectedMail && selectedMail.id === mail.id
                                ? isDarkMode ? "text-blue-300" : "text-blue-900"
                                : isDarkMode ? "text-slate-50" : "text-gray-900"
                            }`}
                            >
                              {mail.subject || "(No subject)"}
                            </span>
                            {mail.date && (
                              <span
                                className={`text-xs whitespace-nowrap flex-shrink-0 ${
                                isDarkMode ? "text-slate-500" : "text-gray-500"
                              }`}
                              >
                                {formatEmailDate(mail.date)}
                              </span>
                            )}
                          </div>
                          <div
                            className={`text-xs mb-2 truncate min-w-0 ${
                              isDarkMode ? "text-slate-400" : "text-gray-600"
                            }`}
                          >
                            {mail.from}
                          </div>
                          <div
                            className={`text-xs line-clamp-2 leading-relaxed break-words min-w-0 ${
                              isDarkMode ? "text-slate-500" : "text-gray-500"
                            }`}
                          >
                            {mail.snippet}
                          </div>
                        </button>
                      ))}
                    </div>
                  </div>

                  {mailLoading && (
                    <div
                      className={`absolute inset-0 flex items-center justify-center pointer-events-none ${
                        isDarkMode
                          ? "bg-slate-950/40 backdrop-blur-sm"
                          : "bg-white/70 backdrop-blur-md"
                      }`}
                    >
                      <div
                        className={`rounded-2xl px-6 py-4 shadow-xl backdrop-blur-md border ${
                          isDarkMode
                            ? "bg-slate-900/70 border-slate-700"
                            : "bg-white/80 border-gray-200"
                        }`}
                      >
                        <div className="flex items-center gap-3">
                          <EnvelopeIcon
                            className={`h-8 w-8 ${
                              isDarkMode ? "text-blue-400" : "text-blue-500"
                            } animate-bounce`}
                          />
                          <div className="flex flex-col gap-1">
                            <span
                              className={`text-sm font-semibold ${
                                isDarkMode ? "text-slate-100" : "text-gray-800"
                              }`}
                            >
                              Fetching emails…
                            </span>
                            {mailFunFact && (
                              <span
                                className={`text-xs ${
                                  isDarkMode ? "text-slate-300" : "text-gray-600"
                                }`}
                              >
                                {`Did you know? ${mailFunFact}`}
                              </span>
                            )}
                          </div>
                        </div>
                      </div>
                    </div>
                  )}
                </div>

                {/* Mail Preview — only show when a mail is selected */}
                {selectedMail && (
                  <div className={`flex-1 overflow-y-auto mail-scroll p-6 transition-opacity duration-200 relative transition-colors ${
                    isDarkMode ? "bg-slate-900" : "bg-gray-50"
                  }`}>
                    {/* Close button */}
                    <button
                      onClick={() => {
                        setSelectedMail(null);
                        setEmailAnalysis(null);
                      }}
                      className={`absolute top-4 right-4 h-8 w-8 flex items-center justify-center rounded-lg border shadow-sm transition ${
                        isDarkMode
                          ? "bg-slate-800 hover:bg-slate-700 border-slate-600"
                          : "bg-white hover:bg-gray-100 border-gray-300"
                      }`}
                      title="Close preview"
                    >
                      <XMarkIcon className={`h-4 w-4 ${
                        isDarkMode ? "text-slate-200" : "text-gray-600"
                      }`} />
                    </button>

                    {/* Email Header */}
                    <div className="mb-4 pr-10">
                      <div className={`text-lg font-semibold mb-2 ${
                        isDarkMode ? "text-slate-50" : "text-gray-900"
                      }`}>
                        {selectedMail.subject || "(No subject)"}
                      </div>
                      {selectedMail.from && (
                        <div className={`text-sm mb-1 ${
                          isDarkMode ? "text-slate-400" : "text-gray-600"
                        }`}>
                          <span className="font-medium">From:</span> {selectedMail.from}
                        </div>
                      )}
                      {selectedMail.date && (
                        <div className={`text-xs mb-3 ${
                          isDarkMode ? "text-slate-500" : "text-gray-500"
                        }`}>
                          {selectedMail.date}
                        </div>
                      )}
                      
                      {/* Reply and Reply All Buttons */}
                      <div className="flex gap-2 mt-3 relative">
                        {(draftSaving || forwarding) && (
                          <div className={`absolute inset-0 flex items-center justify-center rounded-lg z-10 ${
                            isDarkMode
                              ? "bg-slate-950/80 backdrop-blur-sm"
                              : "bg-white/90 backdrop-blur-sm"
                          }`}>
                            <div className="flex flex-col items-center gap-2">
                              <div className={`h-6 w-6 rounded-full border-2 border-t-transparent animate-spin ${
                                isDarkMode ? "border-blue-400" : "border-blue-500"
                              }`} />
                              <span className={`text-xs ${
                                isDarkMode ? "text-slate-300" : "text-gray-600"
                              }`}>
                                {forwarding ? "Generating forward draft..." : "Generating AI draft reply..."}
                              </span>
                            </div>
                          </div>
                        )}
                        <button
                          onClick={handleReply}
                          disabled={!replyInfo || draftSaving || forwarding}
                          className={`flex items-center gap-2 px-3 py-1.5 rounded-lg text-xs font-medium transition ${
                            isDarkMode
                              ? "bg-slate-700 hover:bg-slate-600 text-slate-200 border border-slate-600 disabled:opacity-50 disabled:cursor-not-allowed"
                              : "bg-white hover:bg-gray-50 text-gray-700 border border-gray-300 shadow-sm hover:shadow disabled:opacity-50 disabled:cursor-not-allowed"
                          }`}
                        >
                          <ArrowUturnLeftIcon className="h-4 w-4" />
                          Reply
                        </button>
                        <button
                          onClick={handleReplyAll}
                          disabled={!replyInfo || draftSaving || forwarding}
                          className={`flex items-center gap-2 px-3 py-1.5 rounded-lg text-xs font-medium transition ${
                            isDarkMode
                              ? "bg-slate-700 hover:bg-slate-600 text-slate-200 border border-slate-600 disabled:opacity-50 disabled:cursor-not-allowed"
                              : "bg-white hover:bg-gray-50 text-gray-700 border border-gray-300 shadow-sm hover:shadow disabled:opacity-50 disabled:cursor-not-allowed"
                          }`}
                        >
                          <ArrowUturnLeftIcon className="h-4 w-4" />
                          Reply All
                        </button>
                        <button
                          onClick={handleForward}
                          disabled={draftSaving || forwarding}
                          className={`flex items-center gap-2 px-3 py-1.5 rounded-lg text-xs font-medium transition ${
                            isDarkMode
                              ? "bg-slate-700 hover:bg-slate-600 text-slate-200 border border-slate-600 disabled:opacity-50 disabled:cursor-not-allowed"
                              : "bg-white hover:bg-gray-50 text-gray-700 border border-gray-300 shadow-sm hover:shadow disabled:opacity-50 disabled:cursor-not-allowed"
                          }`}
                        >
                          <ArrowRightIcon className="h-4 w-4" />
                          Forward
                        </button>
                      </div>
                    </div>

                    {/* AI Summary Card */}
                    {analyzing && (
                      <div className={`mb-4 p-4 rounded-lg border ${
                        isDarkMode
                          ? "bg-slate-800 border-slate-700"
                          : "bg-blue-50 border-blue-200"
                      }`}>
                        <div className={`text-sm ${
                          isDarkMode ? "text-slate-300" : "text-blue-700"
                        }`}>
                          Analyzing email...
                        </div>
                      </div>
                    )}

                    {emailAnalysis?.summary && (
                      <div className={`mb-5 p-4 rounded-lg border-2 ${
                        isDarkMode
                          ? "bg-slate-800 border-blue-500/30"
                          : "bg-blue-50 border-blue-300"
                      }`}>
                        <div className={`text-xs font-bold mb-2.5 ${
                          isDarkMode ? "text-blue-300" : "text-blue-700"
                        }`}>
                          Summary
                        </div>
                        <div className={`text-sm leading-relaxed ${
                          isDarkMode ? "text-slate-200" : "text-gray-800"
                        }`}>
                          {emailAnalysis.summary}
                        </div>
                      </div>
                    )}

                    {/* Quick Reply Buttons */}
                    {emailAnalysis?.quick_replies && emailAnalysis.quick_replies.length > 0 && (
                      <div className="mb-5 relative">
                        <div className={`text-xs font-semibold mb-3 ${
                          isDarkMode ? "text-slate-300" : "text-gray-700"
                        }`}>
                          Quick Reply
                        </div>
                        <div className="flex flex-col gap-2.5 relative">
                          {emailAnalysis.quick_replies.map((reply, idx) => (
                            <button
                              key={idx}
                              onClick={() => handleQuickReply(reply, idx)}
                              disabled={creatingDraft}
                              className={`px-4 py-2.5 rounded-lg text-sm font-medium transition text-left relative ${
                                selectedQuickReplyIndex === idx
                                  ? isDarkMode
                                    ? "bg-slate-700 text-slate-200 border-2 border-blue-500 shadow-lg shadow-blue-500/20"
                                    : "bg-white text-gray-700 border-2 border-blue-500 shadow-lg shadow-blue-500/20"
                                  : isDarkMode
                                    ? "bg-slate-700 hover:bg-slate-600 text-slate-200 border border-slate-600"
                                    : "bg-white hover:bg-gray-50 text-gray-700 border border-gray-300 shadow-sm hover:shadow"
                              } ${creatingDraft ? "opacity-60 cursor-not-allowed" : ""}`}
                            >
                              {reply}
                              {selectedQuickReplyIndex === idx && creatingDraft && (
                                <span className="absolute right-3 top-1/2 -translate-y-1/2">
                                  <div className={`h-4 w-4 rounded-full border-2 border-t-transparent animate-spin ${
                                    isDarkMode ? "border-slate-400" : "border-gray-500"
                                  }`} />
                                </span>
                              )}
                            </button>
                          ))}
                          {creatingDraft && (
                            <div className={`absolute inset-0 flex items-center justify-center rounded-lg ${
                              isDarkMode
                                ? "bg-slate-900/50 backdrop-blur-sm"
                                : "bg-white/70 backdrop-blur-sm"
                            }`}>
                              <div className="flex flex-col items-center gap-2">
                                <div className={`h-6 w-6 rounded-full border-2 border-t-transparent animate-spin ${
                                  isDarkMode ? "border-slate-400" : "border-gray-500"
                                }`} />
                                <span className={`text-xs ${
                                  isDarkMode ? "text-slate-300" : "text-gray-600"
                                }`}>
                                  Creating draft...
                                </span>
                              </div>
                            </div>
                          )}
                        </div>
                      </div>
                    )}

                    {/* Tasks List */}
                    {emailAnalysis?.tasks && emailAnalysis.tasks.length > 0 && (
                      <div className="mb-5">
                        <div className={`text-xs font-semibold mb-3 ${
                          isDarkMode ? "text-slate-300" : "text-gray-700"
                        }`}>
                          Tasks
                        </div>
                        <div className={`space-y-3 p-4 rounded-lg border ${
                          isDarkMode
                            ? "bg-slate-800 border-slate-700"
                            : "bg-white border-gray-200"
                        }`}>
                          {emailAnalysis.tasks.map((task, idx) => (
                            <div
                              key={idx}
                              className="flex items-start gap-3 pb-2 border-b last:border-b-0 last:pb-0"
                            >
                              <input
                                type="checkbox"
                                className="mt-0.5 h-4 w-4 rounded border-gray-300 text-blue-600 focus:ring-blue-500 cursor-pointer"
                              />
                              <div className="flex-1">
                                <div className={`text-sm font-medium ${
                                  isDarkMode ? "text-slate-200" : "text-gray-900"
                                }`}>
                                  {task.task}
                                </div>
                                {task.due_date && (
                                  <div className={`text-xs mt-1.5 ${
                                    isDarkMode ? "text-slate-400" : "text-gray-500"
                                  }`}>
                                    {task.due_date}
                                  </div>
                                )}
                              </div>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}

                    {/* Email Body */}
                    <div className={`text-sm whitespace-pre-wrap leading-relaxed p-4 rounded-lg border transition-colors ${
                      isDarkMode
                        ? "text-slate-200 bg-slate-800 border-slate-700"
                        : "text-gray-700 bg-white border-gray-200"
                    }`}>
                      {selectedMail.snippet ||
                        "No full body loaded – ask Genie to open this email in detail if needed."}
                    </div>
                  </div>
                )}
              </div>
            </section>
          </>
        )}
      </div>
    </div>
  );
}
