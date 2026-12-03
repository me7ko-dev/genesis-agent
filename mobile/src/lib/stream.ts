import type { GenesisEvent } from './protocol';

// Само временният текст, извън историята. При много дълъг отговор пазим
// края на потока; окончателното съобщение идва по стария път, без този лимит.
export const MAX_PREVIEW_CHARS = 32_768;

export function nextStreamPreview(
  current: string | null,
  events: readonly GenesisEvent[],
  reset: boolean,
  running: boolean,
): string | null {
  if (!running) return null;
  let text = reset ? null : current;
  for (const event of events) {
    switch (event.type) {
      case 'delta':
        // start е и смяна на доставчика, и пълна снимка след сгъване на
        // сървърния буфер. Не долепваме стария текст в нито един от тези случаи.
        if (typeof event.text !== 'string' || (event.start !== true && text === null)) break;
        text = event.start === true ? event.text : (text ?? '') + event.text;
        if (text.length > MAX_PREVIEW_CHARS) {
          let start = text.length - MAX_PREVIEW_CHARS + 1;
          // Не оставяме самотната втора половина на емоджи след отрязването.
          if ((text.charCodeAt(start) & 0xFC00) === 0xDC00) start++;
          text = '…' + text.slice(start);
        }
        break;
      case 'thinking':
      case 'progress':
        break;
      default:
        // Същото правило като remote_server._KEEPS_LIVE. Затваря и при
        // delta_end, инструмент, краен отговор, грешка или нов разговор.
        text = null;
    }
  }
  return text;
}
