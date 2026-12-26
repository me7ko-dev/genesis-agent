/**
 * Изпращането на едно съобщение: по едно наведнъж и с идентификатор, който
 * преживява повторен опит.
 *
 * Одит 2026-10-11: „Изпрати“ проверяваше само `busy`, а то идва чак с
 * отговора — две докосвания през 150 ms пускаха /plan два пъти (вкл. и пак
 * изкл.). И отговор, изгубен по LAN, оставяше „няма връзка“; второто
 * натискане пускаше хода пак. Сега второто докосване, докато първото е на
 * път, не прави нищо, а повторният опит със СЪЩИЯ текст носи същия `mid` —
 * сървърът отговаря с първия отговор, без втори ход.
 *
 * Преглед 2026-10-11: `mid` се пазеше без край — по-късно, нарочно изпратено
 * „продължи“ или второ /plan (менюто вече предлага „Изпълни плана“) идваше
 * със стария `mid` и сървърът го поглъщаше: 1 ход вместо 2. Сега `mid` се
 * забравя при потвърден от сървъра mid, а за стари сървъри без mids —
 * по балончето със същия текст. Най-късно RETRY_WINDOW_MS след последния
 * опит следващото изпращане получава нов mid.
 */
export const RETRY_WINDOW_MS = 2 * 60 * 1000;

type Unsent = { text: string; attachments: string; mid: string; at: number };

export class Outbox {
  private inFlight = false;
  private unsent: Unsent | null = null;
  // Exact receipts are distinct from the legacy text-based retry heuristic.
  private receipt: { mid: string; at: number; accept: () => void } | null = null;
  private readonly newMid: () => string;
  private readonly now: () => number;

  // Без „parameter property“: тестовете под Node само махат типовете.
  constructor(newMid: () => string, now: () => number = Date.now) {
    this.newMid = newMid;
    this.now = now;
  }

  get sending(): boolean {
    return this.inFlight;
  }

  /** null — друго изпращане още е на път; това докосване не направи нищо.
   *  Хвърлената грешка минава нататък, а `mid` се пази за повторния опит.
   *
   *  `attachments` — кои снимки носи съобщението (идентификаторите им,
   *  2026-10-15): повторният опит е „същият“ само със същия текст И същите
   *  снимки. Иначе празен текст със снимка А, изгубен отговор, после празен
   *  текст със снимка Б получаваше стария `mid` и сървърът отговаряше с хода
   *  на А, без да види Б. */
  async send<T>(text: string, deliver: (text: string, mid: string) => Promise<T>, attachments = '', onAccepted?: () => void): Promise<T | null> {
    if (this.inFlight) return null;
    this.inFlight = true;
    const last = this.unsent;
    // Часовник, върнат назад, не е „в прозореца“ (вълна 5, 2026-10-11).
    const age = last === null ? -1 : this.now() - last.at;
    const retry = last !== null && last.text === text && last.attachments === attachments
      && age >= 0 && age < RETRY_WINDOW_MS;
    const mid = retry ? last.mid : this.newMid();
    // Прозорецът тече от последния опит: оператор, който натиска пак и пак
    // без връзка, не получава нов `mid` насред повторенията.
    this.unsent = { text, attachments, mid, at: this.now() };
    this.receipt = onAccepted ? { mid, at: this.unsent.at, accept: onAccepted } : null;
    try {
      const reply = await deliver(text, mid);
      // Отговор има — сървърът е решил (прието, „busy“, „too_long“…).
      this.unsent = null;
      this.receipt = null;
      return reply;
    } finally {
      this.inFlight = false;
    }
  }

  /** Новите събития от сървъра: `mid`-ът в списъка с приетите
   *  (`mids` на `events`) значи, че сървърът го е приел — следващото
   *  изпращане е нов ход. Само за стари сървъри без `mids` остава
   *  евристиката по балончето със същия текст.
   *
   *  Вълна 5, 2026-10-11: само по балончето reset страница без него (дълъг
   *  ход, докато телефонът е офлайн) и „/clear“ (няма балонче) оставяха
   *  стария `mid`, а нарочното повторение в прозореца се поглъщаше. */
  seen(events: readonly { type: string; text?: string }[], accepted?: readonly string[]): void {
    const mids = Array.isArray(accepted) ? accepted : [];
    const receipt = this.receipt;
    if (receipt) {
      const age = this.now() - receipt.at;
      if (age < 0 || age >= RETRY_WINDOW_MS) {
        this.receipt = null;
      } else if (mids.includes(receipt.mid)) {
        this.receipt = null;
        receipt.accept();
      }
    }
    const pending = this.unsent;
    if (pending === null) return;
    if (accepted !== undefined) {
      // A delayed poll can contain the same text from a different phone or
      // earlier turn. On a server with mids, absence of our ID is unknown,
      // not acceptance; keep the retry ID even if the matching text appears.
      if (mids.includes(pending.mid)) this.unsent = null;
      return;
    }
    const text = pending.text.trim();
    // Само снимки, без текст: балончето носи въпроса на сървъра
    // (IMAGE_QUESTION), не празното — решават `mids` (2026-10-15).
    if (!text) return;
    if (events.some((e) => e.type === 'user' && (e.text ?? '').trim() === text)) this.unsent = null;
  }
}
