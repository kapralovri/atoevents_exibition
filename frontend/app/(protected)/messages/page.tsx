"use client";

import { useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import { MessageThread } from "@/components/message-thread";
import { apiFetch } from "@/lib/api";
import { toast } from "sonner";

export default function MessagesPage() {
  const [exhibitorId, setExhibitorId] = useState<number | null>(null);

  useEffect(() => {
    apiFetch<{ id: number }>("/portal/me/exhibitor")
      .then((exhibitor) => setExhibitorId(exhibitor.id))
      .catch(() => toast.error("Failed to open the conversation"));
  }, []);

  return (
    <div className="space-y-6 animate-fade-up">
      <div>
        <h1 className="page-title">Messages</h1>
        <p className="page-description">Chat with the ATO COMM team about any part of your participation</p>
      </div>
      {exhibitorId ? (
        <MessageThread exhibitorId={exhibitorId} currentRole="exhibitor" />
      ) : (
        <div className="flex items-center justify-center py-24">
          <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" aria-label="Loading conversation" />
        </div>
      )}
    </div>
  );
}
