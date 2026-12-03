// The parts of Chatwoot's API payloads the panel reads. Conversation ids are Chatwoot's display ids, as in its API.

export interface Sender {
  id: number;
  name: string;
  available_name?: string;
  thumbnail?: string;
  avatar_url?: string;
  type?: string; // contact | user | agent_bot
  phone_number?: string | null;
}

export interface Attachment {
  id: number;
  file_type: 'image' | 'audio' | 'video' | 'file' | 'location' | 'fallback' | 'contact' | string;
  data_url: string;
  thumb_url?: string;
  file_size?: number;
  extension?: string | null;
  transcribed_text?: string;
}

export interface Message {
  id: number;
  content: string | null;
  conversation_id: number;
  message_type: number; // 0 incoming, 1 outgoing, 2 activity, 3 template
  private: boolean;
  status?: string; // sent | delivered | read | failed | progress
  created_at: number;
  content_attributes?: Record<string, unknown>;
  attachments?: Attachment[];
  sender?: Sender | null;
  sender_type?: string;
  source_id?: string | null;
  echo_id?: string;
}

export interface Contact {
  id: number;
  name: string;
  phone_number?: string | null;
  identifier?: string | null;
  thumbnail?: string;
  group_type?: string;
  custom_attributes?: Record<string, unknown>;
  additional_attributes?: Record<string, unknown>;
}

export interface Conversation {
  id: number;
  inbox_id: number;
  status: string; // open | pending | resolved | snoozed
  group_type: 'individual' | 'group' | string;
  unread_count: number;
  last_activity_at: number;
  labels: string[];
  custom_attributes?: Record<string, unknown>;
  can_reply?: boolean;
  meta: {
    sender: Contact;
    assignee?: { id: number; name: string } | null;
    channel?: string;
  };
  last_non_activity_message?: Message | null;
}

export interface Inbox {
  id: number;
  name: string;
  channel_type: string;
  phone_number?: string | null;
}

export interface Profile {
  id: number;
  name: string;
  available_name?: string;
  avatar_url?: string;
  account_id: number;
  pubsub_token: string;
  accounts?: { id: number; name: string }[];
}

export interface Macro {
  id: number;
  name: string;
  actions: { action_name: string; action_params?: unknown[] }[];
}
