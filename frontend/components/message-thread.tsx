"use client";

import { startTransition, useCallback, useEffect, useRef, useState } from "react";
import {
  CheckCircle2,
  Download,
  FileText,
  Loader2,
  MessageCircle,
  Paperclip,
  Send,
  X,
} from "lucide-react";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { apiFetch } from "@/lib/api";
import { toast } from "sonner";

interface ChatMessage {
  id: number;
  body: string | null;
  sender_role: "admin" | "exhibitor";
  sender_email: string;
  created_at: string | null;
  attachment_filename: string | null;
  attachment_size_bytes: number | null;
  attachment_url: string | null;
}

function formatFileSize(bytes: number | null) {
  if (!bytes) return "";
  return bytes >= 1024 * 1024
    ? `${(bytes / (1024 * 1024)).toFixed(1)} MB`
    : `${Math.ceil(bytes / 1024)} KB`;
}

export function MessageThread({
  exhibitorId,
  currentRole,
}: {
  exhibitorId: number;
  currentRole: "admin" | "exhibitor";
}) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [text, setText] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [loading, setLoading] = useState(true);
  const [sending, setSending] = useState(false);
  const [loadError, setLoadError] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);

  const loadMessages = useCallback(async (initial = false) => {
    if (initial) setLoading(true);
    try {
      const rows = await apiFetch<ChatMessage[]>(`/portal/exhibitors/${exhibitorId}/messages`);
      setMessages(rows);
      setLoadError(false);
    } catch {
      setLoadError(true);
    } finally {
      if (initial) setLoading(false);
    }
  }, [exhibitorId]);

  useEffect(() => {
    startTransition(() => {
      loadMessages(true);
    });
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") loadMessages();
    }, 3000);
    return () => window.clearInterval(timer);
  }, [loadMessages]);

  useEffect(() => {
    const container = scrollRef.current;
    if (container) container.scrollTop = container.scrollHeight;
  }, [messages.length]);

  function chooseFile(selected: File | undefined) {
    if (!selected) return;
    if (selected.size === 0) {
      toast.error("The selected file is empty");
      return;
    }
    if (selected.size > 25 * 1024 * 1024) {
      toast.error("Attachments must be no larger than 25 MB");
      return;
    }
    setFile(selected);
  }

  async function sendMessage() {
    const body = text.trim();
    if ((!body && !file) || sending) return;
    setSending(true);
    try {
      let attachmentKey: string | null = null;
      if (file) {
        const contentType = file.type || "application/octet-stream";
        const upload = await apiFetch<{ upload_url: string; s3_key: string }>(
          `/portal/exhibitors/${exhibitorId}/messages/presign`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              filename: file.name,
              content_type: contentType,
              file_size: file.size,
            }),
          },
        );
        const response = await fetch(upload.upload_url, {
          method: "PUT",
          headers: { "Content-Type": contentType },
          body: file,
        });
        if (!response.ok) throw new Error("File upload failed. Please try again.");
        attachmentKey = upload.s3_key;
      }

      const message = await apiFetch<ChatMessage>(`/portal/exhibitors/${exhibitorId}/messages`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          body: body || null,
          attachment_s3_key: attachmentKey,
          attachment_filename: file?.name ?? null,
        }),
      });
      setMessages((current) => current.some((item) => item.id === message.id) ? current : [...current, message]);
      setText("");
      setFile(null);
      if (fileInputRef.current) fileInputRef.current.value = "";
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Message could not be sent");
    } finally {
      setSending(false);
    }
  }

  return (
    <Card id="messages" className="card-elevated scroll-mt-6 overflow-hidden">
      <CardHeader className="pb-4">
        <div className="flex items-center gap-3">
          <div
            className="h-10 w-10 rounded-xl flex items-center justify-center shrink-0"
            style={{ background: "hsl(209 65% 21% / 0.08)" }}
          >
            <MessageCircle className="h-5 w-5" style={{ color: "hsl(209 65% 38%)" }} />
          </div>
          <div>
            <CardTitle className="text-base">
              {currentRole === "admin" ? "Exhibitor conversation" : "Conversation with ATO COMM"}
            </CardTitle>
            <CardDescription className="mt-1 text-xs">
              One conversation for all questions, files and stand sections. New messages also trigger an email notification.
            </CardDescription>
          </div>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        <div
          ref={scrollRef}
          role="log"
          aria-live="polite"
          aria-label="Conversation messages"
          className="h-[360px] overflow-y-auto rounded-xl p-4 space-y-3"
          style={{ background: "hsl(210 25% 98%)", border: "1px solid hsl(var(--border))" }}
        >
          {loading ? (
            <div className="h-full flex items-center justify-center">
              <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" aria-label="Loading messages" />
            </div>
          ) : loadError ? (
            <div className="h-full flex flex-col items-center justify-center gap-3 text-center">
              <p className="text-sm text-muted-foreground">Messages could not be loaded.</p>
              <button
                type="button"
                onClick={() => loadMessages(true)}
                className="min-h-11 rounded-lg px-4 text-sm font-semibold"
                style={{ background: "hsl(209 65% 21% / 0.08)", color: "hsl(209 65% 28%)" }}
              >
                Try again
              </button>
            </div>
          ) : messages.length === 0 ? (
            <div className="h-full flex flex-col items-center justify-center gap-2 text-center px-4">
              <MessageCircle className="h-8 w-8" style={{ color: "hsl(209 65% 38% / 0.45)" }} />
              <p className="text-sm font-semibold text-foreground">No messages yet</p>
              <p className="text-xs text-muted-foreground max-w-sm">
                Start the conversation below. You can write a message, attach a file, or do both.
              </p>
            </div>
          ) : (
            messages.map((message) => {
              const own = message.sender_role === currentRole;
              return (
                <div key={message.id} className={`flex flex-col ${own ? "items-end" : "items-start"}`}>
                  <div
                    className="max-w-[88%] sm:max-w-[75%] rounded-2xl px-4 py-3 shadow-sm"
                    style={{
                      background: own ? "hsl(209 65% 24%)" : "hsl(0 0% 100%)",
                      color: own ? "hsl(0 0% 100%)" : "hsl(215 25% 20%)",
                      border: own ? "1px solid hsl(209 65% 24%)" : "1px solid hsl(213 20% 88%)",
                      borderBottomRightRadius: own ? 4 : undefined,
                      borderBottomLeftRadius: own ? undefined : 4,
                    }}
                  >
                    {message.body && <p className="text-sm leading-relaxed whitespace-pre-wrap break-words">{message.body}</p>}
                    {message.attachment_url && (
                      <a
                        href={message.attachment_url}
                        target="_blank"
                        rel="noreferrer"
                        className="mt-2 flex items-center gap-2 rounded-lg px-3 py-2 text-xs font-medium"
                        style={{
                          background: own ? "hsl(0 0% 100% / 0.12)" : "hsl(209 65% 21% / 0.06)",
                          color: own ? "white" : "hsl(209 65% 30%)",
                          marginTop: message.body ? 8 : 0,
                        }}
                      >
                        <FileText className="h-4 w-4 shrink-0" />
                        <span className="min-w-0 break-all">{message.attachment_filename}</span>
                        <span className="shrink-0 opacity-75">{formatFileSize(message.attachment_size_bytes)}</span>
                        <Download className="h-3.5 w-3.5 shrink-0" />
                      </a>
                    )}
                  </div>
                  <div className="flex items-center gap-1.5 mt-1 px-1 text-[11px] text-muted-foreground">
                    <span>{message.sender_role === "admin" ? "ATO COMM" : message.sender_email}</span>
                    <span>·</span>
                    <time dateTime={message.created_at ?? undefined}>
                      {message.created_at ? new Date(message.created_at).toLocaleString("en-GB", { dateStyle: "short", timeStyle: "short" }) : ""}
                    </time>
                    {own && <CheckCircle2 className="h-3 w-3" aria-label="Sent" />}
                  </div>
                </div>
              );
            })
          )}
        </div>

        <div className="space-y-2">
          <label htmlFor={`message-text-${exhibitorId}`} className="text-xs font-semibold text-foreground">
            New message
          </label>
          <textarea
            id={`message-text-${exhibitorId}`}
            value={text}
            onChange={(event) => setText(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey) {
                event.preventDefault();
                sendMessage();
              }
            }}
            placeholder="Write your message…"
            rows={3}
            maxLength={5000}
            disabled={sending}
            className="w-full resize-none rounded-xl border border-input bg-background px-3 py-3 text-base sm:text-sm outline-none focus:ring-2 focus:ring-[hsl(209_65%_38%)] disabled:opacity-50"
          />
          <div className="flex items-center justify-between gap-3 flex-wrap">
            <div className="flex items-center gap-2 min-w-0">
              <input
                ref={fileInputRef}
                id={`message-file-${exhibitorId}`}
                type="file"
                className="hidden"
                disabled={sending}
                onChange={(event) => chooseFile(event.target.files?.[0])}
              />
              <label
                htmlFor={`message-file-${exhibitorId}`}
                className="min-h-11 inline-flex items-center gap-2 rounded-lg px-3 text-xs font-semibold cursor-pointer transition-colors"
                style={{ background: "hsl(209 65% 21% / 0.07)", color: "hsl(209 65% 30%)" }}
              >
                <Paperclip className="h-4 w-4" />
                Attach file
              </label>
              {file && (
                <div className="flex items-center gap-1.5 min-w-0 text-xs text-muted-foreground">
                  <span className="max-w-[180px] truncate">{file.name}</span>
                  <span>{formatFileSize(file.size)}</span>
                  <button
                    type="button"
                    onClick={() => {
                      setFile(null);
                      if (fileInputRef.current) fileInputRef.current.value = "";
                    }}
                    className="h-11 w-11 inline-flex items-center justify-center"
                    aria-label="Remove attachment"
                  >
                    <X className="h-4 w-4" />
                  </button>
                </div>
              )}
            </div>
            <button
              type="button"
              onClick={sendMessage}
              disabled={sending || (!text.trim() && !file)}
              className="min-h-11 inline-flex items-center justify-center gap-2 rounded-xl px-5 text-sm font-semibold text-white transition-opacity disabled:cursor-not-allowed disabled:opacity-40"
              style={{ background: "hsl(209 65% 24%)" }}
            >
              {sending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}
              {sending ? "Sending…" : "Send"}
            </button>
          </div>
          <p className="text-[11px] text-muted-foreground">Files up to 25 MB · Enter to send · Shift + Enter for a new line</p>
        </div>
      </CardContent>
    </Card>
  );
}
