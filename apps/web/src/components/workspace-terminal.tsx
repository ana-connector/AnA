"use client";

import { useEffect, useRef, useState } from "react";
import { FitAddon } from "@xterm/addon-fit";
import { Terminal } from "@xterm/xterm";
import "@xterm/xterm/css/xterm.css";
import { wsBase } from "@/lib/api";
import { Button } from "@/components/ui/button";

export function WorkspaceTerminal({ workspaceId, accessKey }: { workspaceId: string; accessKey: string }) {
  const host = useRef<HTMLDivElement>(null);
  const socketRef = useRef<WebSocket>(null);
  const [connection, setConnection] = useState<"connecting" | "open" | "closed">("connecting");
  const [restart, setRestart] = useState(0);

  useEffect(() => {
    if (!host.current || !accessKey) return;
    const node = host.current;
    const terminal = new Terminal({ cursorBlink: true, scrollback: 3000, fontSize: 13,
      theme: { background: "#171a21", foreground: "#e0e5f0" } });
    const fit = new FitAddon();
    terminal.loadAddon(fit);
    terminal.open(node);
    const url = new URL(wsBase());
    url.pathname = url.pathname.replace(/\/ws\/chat$/, "/ws/workspace-terminal");
    url.searchParams.set("workspace", workspaceId);
    const socket = new WebSocket(url);
    socket.binaryType = "arraybuffer";
    socketRef.current = socket;
    const send = (value: object) => {
      if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(value));
    };
    const input = terminal.onData((text) => send({ type: "input", text }));
    const size = terminal.onResize(({ rows, cols }) => send({ type: "resize", rows, cols }));
    const fitNow = () => { if (node.clientWidth > 0 && node.clientHeight > 0) fit.fit(); };
    const observer = new ResizeObserver(fitNow);
    observer.observe(node);
    socket.onopen = () => {
      send({ key: accessKey });
      fitNow();
      send({ type: "resize", rows: terminal.rows, cols: terminal.cols });
    };
    socket.onmessage = ({ data }) => {
      setConnection("open");
      if (data instanceof ArrayBuffer) terminal.write(new Uint8Array(data));
    };
    socket.onclose = ({ reason }) => {
      setConnection("closed");
      if (reason) terminal.writeln(`\r\n${reason}`);
    };
    return () => {
      observer.disconnect();
      input.dispose();
      size.dispose();
      terminal.dispose();
      socket.onclose = null;
      socket.onmessage = null;
      socket.close();
    };
  }, [workspaceId, accessKey, restart]);

  return <section className="flex min-h-0 flex-1 flex-col gap-3">
    <div className="flex items-center justify-between">
      <span role="status" className="text-xs text-muted-foreground">
        {connection === "open" ? "연결됨" : connection === "closed" ? "연결 종료" : "연결 중…"}
      </span>
      <div className="flex gap-2">
        <Button size="sm" variant="outline" disabled={connection !== "open"}
          onClick={() => socketRef.current?.send(JSON.stringify({ type: "stop" }))}>셸 종료</Button>
        <Button size="sm" variant="outline" onClick={() => { setConnection("connecting"); setRestart((n) => n + 1); }}>다시 연결</Button>
      </div>
    </div>
    <div ref={host} aria-label="워크스페이스 터미널" className="min-h-64 flex-1 overflow-hidden rounded-lg bg-[#171a21] p-2" />
  </section>;
}
