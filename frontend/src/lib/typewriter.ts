const TRIGGER_CHARS = 24;
const TICK_MS = 28;
const MIN_STEP = 2;
const MAX_STEP = 24;
const TARGET_DRAIN_TICKS = 160;

export function createTypewriterController({
  onEmit,
  onDrain,
}: {
  onEmit: (chunk: string) => void;
  onDrain: () => void;
}) {
  let queue: string[] = [];
  let cursor = 0;
  let timer: number | undefined;

  function tick() {
    timer = undefined;
    const remaining = queue.length - cursor;
    const step = Math.min(MAX_STEP, Math.max(MIN_STEP, Math.ceil(remaining / TARGET_DRAIN_TICKS)));
    const chunk = queue.slice(cursor, cursor + step).join("");
    cursor += step;
    onEmit(chunk);
    if (cursor < queue.length) {
      timer = window.setTimeout(tick, TICK_MS);
    } else {
      queue = [];
      cursor = 0;
      onDrain();
    }
  }

  return {
    push(text: string): "immediate" | "queued" {
      if (!text) return "immediate";
      const characters = Array.from(text);
      if (timer === undefined && characters.length < TRIGGER_CHARS) return "immediate";
      for (const character of characters) queue.push(character);
      timer ??= window.setTimeout(tick, TICK_MS);
      return "queued";
    },
    isActive: () => cursor < queue.length || timer !== undefined,
    clear() {
      window.clearTimeout(timer);
      timer = undefined;
      queue = [];
      cursor = 0;
    },
  };
}
