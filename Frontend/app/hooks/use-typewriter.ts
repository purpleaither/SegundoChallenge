import { useEffect, useRef, useState } from "react";

const TICK_MS = 30;
const MAX_DURATION_MS = 6000;
const MIN_CHARS_PER_TICK = 3;

function prefersReducedMotion() {
  return (
    document.documentElement.dataset.reduceMotion === "true" ||
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}

// Avança até o fim da palavra atual para nunca cortar uma palavra no meio.
function nextWordEnd(text: string, from: number) {
  if (from >= text.length) return text.length;
  const offset = text.slice(from).search(/\s/);
  return offset === -1 ? text.length : from + offset;
}

// Fecha negrito/itálico abertos no trecho parcial para o Markdown não exibir asteriscos soltos.
function closeOpenMarkdown(partial: string) {
  let closing = "";
  const withoutBold = partial.replace(/\*\*/g, "");
  if ((withoutBold.match(/\*/g) ?? []).length % 2 === 1) closing += "*";
  if ((partial.match(/\*\*/g) ?? []).length % 2 === 1) closing += "**";
  return partial + closing;
}

/**
 * Revela `text` aos poucos, palavra por palavra, como num chat.
 * Respostas longas aceleram para terminar em até ~6 s. Com "reduzir movimento" ativo, mostra tudo de uma vez.
 */
export function useTypewriter(
  text: string,
  enabled: boolean,
  { onProgress, onDone }: { onProgress?: () => void; onDone?: () => void } = {},
) {
  const [length, setLength] = useState(enabled ? 0 : text.length);
  const callbacks = useRef({ onProgress, onDone });
  callbacks.current = { onProgress, onDone };

  useEffect(() => {
    if (!enabled || prefersReducedMotion()) {
      setLength(text.length);
      if (enabled) callbacks.current.onDone?.();
      return;
    }
    const step = Math.max(MIN_CHARS_PER_TICK, Math.ceil(text.length / (MAX_DURATION_MS / TICK_MS)));
    let current = 0;
    setLength(0);
    const timer = window.setInterval(() => {
      current = nextWordEnd(text, current + step);
      setLength(current);
      if (current >= text.length) {
        window.clearInterval(timer);
        callbacks.current.onDone?.();
      }
    }, TICK_MS);
    return () => window.clearInterval(timer);
  }, [text, enabled]);

  useEffect(() => {
    callbacks.current.onProgress?.();
  }, [length]);

  const done = length >= text.length;
  return { visibleText: done ? text : closeOpenMarkdown(text.slice(0, length)), done };
}
