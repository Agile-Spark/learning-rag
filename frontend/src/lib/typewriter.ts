const TYPEWRITER_TRIGGER_CHARS = 16;
const TYPEWRITER_INTERVAL_MS = 25;
const TYPEWRITER_MIN_STEP = 3;
const TYPEWRITER_MAX_FRAMES = 100;

export function createTypewriter<DoneData>({
  onEmit,
  onComplete,
}: {
  onEmit: (text: string) => void;
  onComplete: (data: DoneData) => void;
}) {
  let queue: string[] = [];
  let cursor = 0;
  let latchedStep = 0;
  let timerId: number | null = null;
  let pendingDone: DoneData | null = null;

  const isDraining = () => timerId !== null || cursor < queue.length;
  const hasPendingDone = () => pendingDone !== null;

  const cancel = () => {
    if (timerId !== null) window.clearInterval(timerId);
    timerId = null;
    queue = [];
    cursor = 0;
    latchedStep = 0;
    pendingDone = null;
  };

  const tick = () => {
    const remaining = queue.length - cursor;
    const step = Math.max(latchedStep, Math.ceil(remaining / TYPEWRITER_MAX_FRAMES));
    const chunk = queue.slice(cursor, cursor + step).join("");
    cursor += step;
    if (cursor >= queue.length) {
      const done = pendingDone;
      cancel();
      if (done !== null) {
        onComplete(done);
        return;
      }
    }
    onEmit(chunk);
  };

  const pushToken = (text: string) => {
    if (!text) return;
    const chars = Array.from(text);
    if (!isDraining() && chars.length < TYPEWRITER_TRIGGER_CHARS) {
      onEmit(text);
      return;
    }
    for (const char of chars) queue.push(char);
    // Keep the minimum pace for this batch as the queue shrinks.
    latchedStep = Math.max(
      latchedStep,
      TYPEWRITER_MIN_STEP,
      Math.ceil((queue.length - cursor) / TYPEWRITER_MAX_FRAMES),
    );
    if (timerId === null) timerId = window.setInterval(tick, TYPEWRITER_INTERVAL_MS);
  };

  const deferDone = (data: DoneData) => {
    if (!isDraining()) return false;
    pendingDone = data;
    return true;
  };

  return { isDraining, hasPendingDone, pushToken, deferDone, cancel };
}
