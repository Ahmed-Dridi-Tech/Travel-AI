import { ChatView } from "@/components/chat/chat-view";
import { parseIndustry } from "@/lib/industry";

// ?industry=travel | medical | realestate: demo personas (display only), read on the server from the URL.
export default function ChatPage({ searchParams }: { searchParams: { industry?: string | string[] } }) {
  return <ChatView industry={parseIndustry(searchParams.industry)} />;
}
