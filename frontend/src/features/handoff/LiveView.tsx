/**
 * The live view of a waiting browser page: screenshots streamed from the worker (only while this is open) and the
 * user's clicks, keys, pasted text and scrolling replayed on the page. Works from any device that reaches Atlas Apply.
 */
import { CornerDownLeft, Delete, Loader2, MoveRight, Send } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Button, Input } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { cn } from "@/lib/cn";
import type { Handoff, HandoffInput } from "@/lib/types";

const FRAME_EVERY_MS = 400;
/** Keys the worker accepts (app/automation/handoff.py ALLOWED_KEYS); printable characters are sent as text. */
const KEYS = new Set(["Enter", "Backspace", "Tab", "Escape", "Delete", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "PageUp", "PageDown", "Home", "End"]);

export function LiveView({ handoff, className }: { handoff: Handoff; className?: string }) {
  const [src, setSrc] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [focused, setFocused] = useState(false);
  const [mark, setMark] = useState<{ x: number; y: number; n: number } | null>(null);
  const [text, setText] = useState("");
  const boxRef = useRef<HTMLDivElement>(null);
  const imgRef = useRef<HTMLImageElement>(null);
  const queue = useRef<Promise<unknown>>(Promise.resolve());
  const typed = useRef("");
  const typeTimer = useRef<number | undefined>(undefined);
  const wheel = useRef({ dy: 0, x: 0, y: 0, timer: undefined as number | undefined });

  // Frames: fetch one after the other (never piling up), only while the tab is visible.
  useEffect(() => {
    let alive = true;
    let timer: number | undefined;
    let current: string | null = null;
    const tick = async () => {
      if (!alive) return;
      if (document.hidden) {
        timer = window.setTimeout(tick, 1000);
        return;
      }
      try {
        const res = await fetch(handoff.frame_url, { credentials: "include", cache: "no-store" });
        if (res.status === 200) {
          const url = URL.createObjectURL(await res.blob());
          if (!alive) return URL.revokeObjectURL(url);
          const previous = current;
          current = url;
          setSrc(url);
          if (previous) window.setTimeout(() => URL.revokeObjectURL(previous), 1000);
        }
      } catch {
        /* a dropped frame; the next one follows */
      }
      if (alive) timer = window.setTimeout(tick, FRAME_EVERY_MS);
    };
    void tick();
    return () => {
      alive = false;
      window.clearTimeout(timer);
      if (current) URL.revokeObjectURL(current);
    };
  }, [handoff.frame_url]);

  /** Inputs go out strictly in order (a click, then the text typed into what it focused). */
  const send = useCallback(
    (body: HandoffInput) => {
      queue.current = queue.current
        .then(() => api.handoffs.input(handoff.id, body))
        .then(() => setError(null))
        .catch((e) => setError(errorMessage(e)));
    },
    [handoff.id],
  );

  const flushTyped = useCallback(() => {
    window.clearTimeout(typeTimer.current);
    if (typed.current) {
      send({ kind: "type", text: typed.current });
      typed.current = "";
    }
  }, [send]);

  /** Viewport CSS pixels of the page under a point of the displayed frame. */
  const toPage = (clientX: number, clientY: number) => {
    const img = imgRef.current;
    if (!img || !img.naturalWidth) return null;
    const r = img.getBoundingClientRect();
    return {
      x: Math.max(0, ((clientX - r.left) * img.naturalWidth) / r.width),
      y: Math.max(0, ((clientY - r.top) * img.naturalHeight) / r.height),
      local: { x: clientX - r.left, y: clientY - r.top },
    };
  };

  // Wheel: a native listener so the Atlas Apply page itself doesn't scroll; batched to one scroll per ~120 ms.
  useEffect(() => {
    const box = boxRef.current;
    if (!box) return;
    const onWheel = (e: WheelEvent) => {
      const p = toPage(e.clientX, e.clientY);
      if (!p) return;
      e.preventDefault();
      const w = wheel.current;
      w.dy += e.deltaMode === 1 ? e.deltaY * 40 : e.deltaY;
      w.x = p.x;
      w.y = p.y;
      if (w.timer === undefined) {
        w.timer = window.setTimeout(() => {
          flushTyped();
          send({ kind: "scroll", dy: Math.max(-3000, Math.min(3000, Math.round(w.dy))), x: w.x, y: w.y });
          w.dy = 0;
          w.timer = undefined;
        }, 120);
      }
    };
    box.addEventListener("wheel", onWheel, { passive: false });
    return () => box.removeEventListener("wheel", onWheel);
  }, [send, flushTyped]);

  const sendText = () => {
    if (!text) return;
    flushTyped();
    send({ kind: "type", text: text.slice(0, 500) });
    setText("");
  };

  return (
    <div className={cn("space-y-2", className)}>
      <div
        ref={boxRef}
        tabIndex={0}
        role="application"
        aria-label="Live view of the application form. Click to interact; type while focused."
        onFocus={() => setFocused(true)}
        onBlur={() => {
          setFocused(false);
          flushTyped();
        }}
        onKeyDown={(e) => {
          if (e.metaKey || e.ctrlKey || e.altKey) return; // shortcuts (and paste) stay with the browser
          if (e.key.length === 1) {
            e.preventDefault();
            typed.current += e.key;
            window.clearTimeout(typeTimer.current);
            typeTimer.current = window.setTimeout(flushTyped, 150);
          } else if (KEYS.has(e.key)) {
            e.preventDefault();
            flushTyped();
            send({ kind: "key", key: e.key });
          }
        }}
        onPaste={(e) => {
          const t = e.clipboardData.getData("text");
          if (!t) return;
          e.preventDefault();
          flushTyped();
          send({ kind: "type", text: t.slice(0, 500) });
        }}
        className={cn(
          "relative overflow-hidden rounded-md border bg-white outline-none",
          focused ? "border-accent ring-3 ring-accent-soft" : "border-line-strong",
        )}
      >
        {src ? (
          <img
            ref={imgRef}
            src={src}
            alt="The waiting application page"
            draggable={false}
            className="block w-full cursor-crosshair select-none"
            onClick={(e) => {
              const p = toPage(e.clientX, e.clientY);
              if (!p) return;
              flushTyped();
              send({ kind: "click", x: Math.round(p.x), y: Math.round(p.y) });
              setMark((m) => ({ ...p.local, n: (m?.n ?? 0) + 1 }));
              boxRef.current?.focus();
            }}
          />
        ) : (
          <div className="flex h-56 items-center justify-center gap-2 text-sm text-fg-3">
            <Loader2 className="size-4 animate-spin" /> Connecting to the page…
          </div>
        )}
        {mark && (
          <span
            key={mark.n}
            aria-hidden
            className="pointer-events-none absolute size-5 -translate-x-1/2 -translate-y-1/2 animate-ping rounded-full border-2 border-accent [animation-iteration-count:1]"
            style={{ left: mark.x, top: mark.y }}
          />
        )}
      </div>
      <div className="flex flex-wrap items-center gap-1.5">
        <form
          className="flex min-w-[220px] flex-1 items-center gap-1.5"
          onSubmit={(e) => {
            e.preventDefault();
            sendText();
          }}
        >
          <Input
            inputSize="sm"
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="Type into the focused field…"
            aria-label="Text to type into the page"
            autoComplete="off"
            maxLength={500}
          />
          <Button type="submit" size="sm" leading={<Send />} disabled={!text}>
            Type
          </Button>
        </form>
        <Button size="sm" variant="ghost" leading={<CornerDownLeft />} onClick={() => send({ kind: "key", key: "Enter" })}>
          Enter
        </Button>
        <Button size="sm" variant="ghost" leading={<MoveRight />} onClick={() => send({ kind: "key", key: "Tab" })}>
          Tab
        </Button>
        <Button size="sm" variant="ghost" leading={<Delete />} onClick={() => send({ kind: "key", key: "Backspace" })}>
          Backspace
        </Button>
      </div>
      <p className="text-2xs text-fg-3">
        Click the picture to click the page; with it focused, type, paste and scroll as usual. Updates a few times a second.
        {error && <span className="ml-1 text-crit-text">{error}</span>}
      </p>
    </div>
  );
}
