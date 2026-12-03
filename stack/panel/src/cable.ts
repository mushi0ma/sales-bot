// Chatwoot's live events (ActionCable, RoomChannel) without the actioncable package: the protocol is a few JSON
// frames. The channel is authorised by the user's pubsub_token; events of the whole account arrive on it.
export type CableState = 'connecting' | 'live' | 'offline';

export function connectCable(
  pubsubToken: string,
  accountId: number,
  userId: number,
  onEvent: (event: string, data: any) => void,
  onState: (s: CableState, reconnected: boolean) => void,
): () => void {
  const identifier = JSON.stringify({ channel: 'RoomChannel', pubsub_token: pubsubToken, account_id: accountId, user_id: userId });
  let ws: WebSocket | null = null;
  let closed = false;
  let wait = 1000;
  let wasLive = false;
  let watchdog = 0;

  const bark = () => {
    clearTimeout(watchdog);
    // The server pings every 3 s; silence for 15 s is a dead socket the browser has not noticed.
    watchdog = window.setTimeout(() => ws?.close(), 15000);
  };

  const open = () => {
    onState('connecting', false);
    ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/cable`);
    ws.onmessage = (e) => {
      bark();
      const m = JSON.parse(e.data);
      if (m.type === 'welcome') ws?.send(JSON.stringify({ command: 'subscribe', identifier }));
      else if (m.type === 'confirm_subscription') {
        wait = 1000;
        onState('live', wasLive);
        wasLive = true;
      } else if (m.type === 'reject_subscription') ws?.close();
      else if (!m.type && m.message?.event) onEvent(m.message.event, m.message.data);
    };
    ws.onclose = () => {
      clearTimeout(watchdog);
      onState('offline', false);
      if (!closed) setTimeout(open, (wait = Math.min(wait * 2, 30000)));
    };
  };
  open();
  return () => {
    closed = true;
    clearTimeout(watchdog);
    ws?.close();
  };
}
