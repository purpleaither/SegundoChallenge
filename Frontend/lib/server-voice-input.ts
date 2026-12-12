export const RECORDING_LIMIT_MS = 60_000;
export const AUDIO_LIMIT_BYTES = 8 * 1024 * 1024;

export function appendTranscript(draft: string, spoken: string) {
  const text = [draft.trim(), spoken.trim()].filter(Boolean).join(' ');
  return { text: text.slice(0, 1000), truncated: text.length > 1000 };
}

export class TranscriptionRequestError extends Error {
  readonly status: number;
  constructor(message: string, status: number) { super(message); this.name = 'TranscriptionRequestError'; this.status = status; }
  get retryable() { return this.status === 0 || this.status === 429 || this.status >= 500; }
}

export async function transcribeAudio(audio: Blob, signal: AbortSignal, request: typeof fetch = fetch, preview = false): Promise<string> {
  if (!audio.size) throw new Error('Não há áudio na gravação. Tente novamente.');
  if (audio.size > AUDIO_LIMIT_BYTES) throw new Error('Gravação muito grande. Grave uma pergunta mais curta.');
  let response: Response;
  try {
    response = await request(preview ? '/api/stt?preview=true' : '/api/stt', { method: 'POST', body: audio, signal, cache: 'no-store', headers: { 'Content-Type': audio.type || 'audio/webm' } });
  } catch (error) {
    if (signal.aborted) throw error;
    throw new TranscriptionRequestError('Não foi possível transcrever. Verifique a conexão e tente novamente.', 0);
  }
  if (!response.ok) {
    const messages: Record<number, string> = {
      413: 'Gravação muito longa. Grave no máximo 60 segundos.',
      415: 'Formato de gravação não suportado. Tente outro navegador.',
      422: 'Não consegui processar o áudio. Grave novamente.',
      429: 'A transcrição está ocupada. Tente novamente em instantes.',
    };
    throw new TranscriptionRequestError(messages[response.status] || 'Não foi possível transcrever. Verifique a conexão e tente novamente.', response.status);
  }
  const result = await response.json();
  if (typeof result.text !== 'string') throw new Error('O serviço retornou uma transcrição inválida.');
  return result.text.trim();
}

/** Independent PCM WAV snapshots retain all spoken context, without container fragments. */
export function pcmWav(chunks: Float32Array[], sampleRate: number, frames: number): Blob {
  const buffer = new ArrayBuffer(44 + frames * 2), view = new DataView(buffer);
  const label = (offset: number, value: string) => { for (let i = 0; i < value.length; i++) view.setUint8(offset + i, value.charCodeAt(i)); };
  label(0, 'RIFF'); view.setUint32(4, 36 + frames * 2, true); label(8, 'WAVE'); label(12, 'fmt ');
  view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
  view.setUint32(24, sampleRate, true); view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true); view.setUint16(34, 16, true); label(36, 'data'); view.setUint32(40, frames * 2, true);
  let index = 0;
  for (const chunk of chunks) for (const value of chunk) {
    if (index >= frames) break;
    const sample = Math.max(-1, Math.min(1, value));
    view.setInt16(44 + index++ * 2, sample < 0 ? sample * 32768 : sample * 32767, true);
  }
  return new Blob([buffer], { type: 'audio/wav' });
}

// Re-evaluate only the current short window; retain a little previous speech for words
// spanning its boundary. A preview is provisional until the window is committed.
export const LIVE_PREVIEW_SECONDS = 1.6;
export const LIVE_WINDOW_SECONDS = 4.8;
export const LIVE_OVERLAP_SECONDS = 0.8;

export function mergeTranscriptOverlap(previous: string, current: string): string {
  const left = previous.trim().split(/\s+/).filter(Boolean);
  const right = current.trim().split(/\s+/).filter(Boolean);
  const normalize = (word: string) => word.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase().replace(/[^\p{L}\p{N}]/gu, '');
  let overlap = Math.min(left.length, right.length, 8);
  for (; overlap > 0; overlap--) {
    const tail = left.slice(-overlap).map(normalize);
    const head = right.slice(0, overlap).map(normalize);
    if (tail.every((word, i) => word && word === head[i])) break;
  }
  return [...left, ...right.slice(overlap)].join(' ');
}

export class ProgressiveTranscriber {
  private chunks: Float32Array[] = [];
  private frames = 0;
  private committedUntil = 0;
  private attempted = 0;
  private stable = '';
  private provisional = '';
  private provisionalEnd = 0;
  private text = '';
  private busy: Promise<void> | null = null;
  private finishing = false;
  private cancelled = false;
  private previewAbort = new AbortController();
  private incomplete = false;
  private abort = new AbortController();
  private sampleRate: number;
  private notify: (text: string) => void;
  private request: (audio: Blob, signal: AbortSignal, preview: boolean) => Promise<string>;

  constructor(sampleRate: number, notify: (text: string) => void,
    request: (audio: Blob, signal: AbortSignal, preview: boolean) => Promise<string> = (audio, signal, preview) => transcribeAudio(audio, signal, fetch, preview)) {
    this.sampleRate = sampleRate; this.notify = notify; this.request = request;
  }

  get isPartial() { return this.incomplete; }
  private get interval() { return Math.round(this.sampleRate * LIVE_PREVIEW_SECONDS); }
  private get window() { return Math.round(this.sampleRate * LIVE_WINDOW_SECONDS); }

  push(samples: Float32Array) {
    if (this.finishing || this.cancelled) return;
    const remaining = this.sampleRate * (RECORDING_LIMIT_MS / 1000) - this.frames;
    if (remaining <= 0) return;
    const chunk = samples.slice(0, remaining);
    if (!chunk.length) return;
    this.chunks.push(chunk); this.frames += chunk.length;
    this.partial();
  }

  private wav(start: number, end: number) {
    const selected: Float32Array[] = [];
    let offset = 0;
    for (const chunk of this.chunks) {
      const limit = offset + chunk.length;
      if (limit > start && offset < end) selected.push(chunk.subarray(Math.max(0, start - offset), Math.min(chunk.length, end - offset)));
      offset = limit;
      if (offset >= end) break;
    }
    return pcmWav(selected, this.sampleRate, end - start);
  }

  private checkCancelled() {
    if (this.cancelled) throw new DOMException('Cancelled', 'AbortError');
  }

  private publish() {
    const result = mergeTranscriptOverlap(this.stable, this.provisional);
    if (result && result !== this.text) { this.text = result; this.notify(result); }
  }

  private accept(text: string, end: number, commit: boolean) {
    // Empty responses (for example trailing silence) must not erase recognized speech.
    if (text.trim()) this.provisional = text.trim();
    this.provisionalEnd = end;
    this.publish();
    if (commit) {
      this.stable = this.text;
      this.provisional = '';
      this.committedUntil = end;
      this.provisionalEnd = end;
      this.attempted = end;
    }
  }

  private partial() {
    if (this.busy || this.finishing || this.cancelled || this.frames - this.committedUntil < this.interval || this.frames - this.attempted < this.interval) return;
    const end = Math.min(this.frames, this.committedUntil + this.window);
    this.attempted = end;
    this.busy = this.snapshot(end, true).then(text => {
      if (!this.cancelled && !this.finishing) this.accept(text, end, end === this.committedUntil + this.window);
    }, () => {
      // Retry on the next recorded interval; do not spin on a failed request or skip audio.
      this.attempted = this.frames;
    }).finally(() => { this.busy = null; this.partial(); });
  }

  private async requestAudio(audio: Blob, preview: boolean, parent: AbortSignal): Promise<string> {
    this.checkCancelled();
    if (parent.aborted) throw new DOMException('Cancelled', 'AbortError');
    const controller = new AbortController();
    const cancel = () => controller.abort();
    parent.addEventListener('abort', cancel, { once: true });
    // Keep the Small preview responsive. The final request may include up to 60 s
    // of speech, so its transport deadline must accommodate the complete audio.
    const timer = setTimeout(cancel, preview ? 12_000 : 45_000);
    try {
      const text = await this.request(audio, controller.signal, preview);
      this.checkCancelled();
      if (controller.signal.aborted) throw new TranscriptionRequestError('A transcrição demorou demais.', 504);
      return text.trim();
    } catch (error) {
      this.checkCancelled();
      if (parent.aborted) throw new DOMException('Cancelled', 'AbortError');
      if (controller.signal.aborted) throw new TranscriptionRequestError('A transcrição demorou demais.', 504);
      throw error;
    } finally {
      clearTimeout(timer);
      parent.removeEventListener('abort', cancel);
    }
  }

  private snapshot(end: number, preview: boolean): Promise<string> {
    const start = Math.max(0, this.committedUntil - Math.round(this.sampleRate * LIVE_OVERLAP_SECONDS));
    // Do not route a failed preview through the slower final model.
    return this.requestAudio(this.wav(start, end), preview, this.previewAbort.signal);
  }

  private wholeRecording(): Blob {
    // At 16 kHz, even a 60-second recording fits the frontend's 4 MiB proxy.
    // If the browser supplies a higher sample rate, downsample before uploading.
    if (this.sampleRate <= 16000) return this.wav(0, this.frames);
    const all = new Float32Array(this.frames);
    let offset = 0;
    for (const chunk of this.chunks) { all.set(chunk, offset); offset += chunk.length; }
    const ratio = this.sampleRate / 16000;
    const count = Math.max(1, Math.floor(this.frames / ratio));
    const downsampled = new Float32Array(count);
    for (let i = 0; i < count; i++) {
      const from = Math.floor(i * ratio), to = Math.min(this.frames, Math.floor((i + 1) * ratio));
      let sum = 0;
      for (let j = from; j < to; j++) sum += all[j];
      downsampled[i] = sum / Math.max(1, to - from);
    }
    return pcmWav([downsampled], 16000, count);
  }

  async finish(): Promise<string> {
    this.finishing = true;
    this.checkCancelled();
    this.previewAbort.abort();
    if (!this.frames) throw new Error('Não há áudio na gravação. Tente novamente.');
    const completeAudio = this.wholeRecording();
    // Always review the complete recording with Medium, including previously
    // committed windows. The preview and final services are independent.
    try {
      const revised = await this.requestAudio(completeAudio, false, this.abort.signal);
      if (revised) {
        this.text = revised;
        return revised;
      }
      if (!this.text) return '';
    } catch (error) {
      this.checkCancelled();
      if (!this.text) {
        // Short recordings may not have received a preview. Attempt Small once
        // rather than lose the recording entirely if the final service fails.
        try {
          const fallback = await this.requestAudio(completeAudio, true, this.abort.signal);
          this.incomplete = true;
          return fallback;
        } catch {
          this.checkCancelled();
          throw error;
        }
      }
    }
    // A failing or empty Medium response must never erase visible text.
    this.incomplete = true;
    return this.text;
  }

  cancel() {
    this.cancelled = true;
    this.abort.abort();
    this.previewAbort.abort();
    this.chunks = [];
  }
}
