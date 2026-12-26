import { Redirect, router } from 'expo-router';
import { useCallback, useEffect, useMemo, useRef, useState, type SetStateAction } from 'react';
import {
  ActivityIndicator, FlatList, KeyboardAvoidingView, type NativeScrollEvent, type NativeSyntheticEvent, Platform, Pressable, StyleSheet, Text, TextInput, View,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import { AssistantMessage, ConfirmCard, Note, TodoPanel, ToolCard, UserBubble, WorkGroup, type SpeakState } from '../components/Cards';
import { AttachMenu, AttachmentStrip, RecordingBar } from '../components/Media';
import { micAvailable, playAudio, stopPlayback, usePlayingKey, useRecorder } from '../lib/audio';
import { appendDictation, imagesLeft, lastSeqOf, replyToRead } from '../lib/media';
import { MAX_MESSAGE, trimDraft } from '../lib/messages';
import { usePairing } from '../lib/pairing';
import { pickFromLibrary, takePhoto, type Attachment, type PickResult } from '../lib/photos';
import type { Pairing } from '../lib/protocol';
import { DEFAULT_PREFS, loadPrefs, savePrefs, type Prefs } from '../lib/storage';
import { useTheme } from '../lib/theme';
import { buildRows, reuseRows, stepLabel, type Row } from '../lib/turns';
import { useGenesis, type Connection } from '../lib/useGenesis';

export default function ChatRoute() {
  const { pairing, loaded } = usePairing();
  if (!loaded) return null;
  if (!pairing) return <Redirect href="/pair" />;
  return <Chat pairing={pairing} />;
}

const CONNECTION_TEXT: Record<Connection, string> = {
  connecting: 'свързване…',
  online: 'на линия',
  offline: 'няма връзка — опитвам пак',
  unauthorized: 'ключът не пасва',
  clock: 'часовникът е разминат',
};

function Chat({ pairing }: { pairing: Pairing }) {
  const theme = useTheme();
  const { unpair } = usePairing();
  const g = useGenesis(pairing);
  const [draft, updateDraft] = useState('');
  const draftRevision = useRef(0);
  const setDraft = (value: SetStateAction<string>) => {
    draftRevision.current += 1;
    updateDraft(value);
  };
  const list = useRef<FlatList<Row>>(null);

  // Ходът като едно цяло (2026-11-23, като в Desktop от 20.11): поредните
  // инструменти са една сгъваема група, не 3–4 екрана карти. reuseRows пази
  // старите редове — списъкът не се рисува пак на всяко допитване.
  const workspace = g.status?.workspace || undefined;
  const lastRows = useRef<Row[]>([]);
  const rows = useMemo(() => {
    lastRows.current = reuseRows(lastRows.current, buildRows(g.items, g.busy));
    return lastRows.current;
  }, [g.items, g.busy]);

  // ── снимки (2026-10-15) ──
  const [attachments, updateAttachments] = useState<Attachment[]>([]);
  const setAttachments = (value: SetStateAction<Attachment[]>) => {
    draftRevision.current += 1;
    updateAttachments(value);
  };
  const [attachOpen, setAttachOpen] = useState(false);
  const [preparing, setPreparing] = useState(false);
  const left = imagesLeft(attachments.length, g.limits);
  const addImages = async (pick: () => Promise<PickResult>) => {
    setAttachOpen(false);
    setPreparing(true);
    try {
      const result = await pick();
      setAttachments((cur) => [...cur, ...result.images].slice(0, g.limits.images));
      if (result.error) g.setError(result.error);
    } catch (e) {
      console.warn('genesis: pick', e instanceof Error ? e.message : String(e));
      g.setError('Снимката не можа да се отвори.');
    } finally {
      setPreparing(false);
    }
  };

  // ── гласът (2026-10-15) ──
  // Диктовката става текст в полето — операторът го чете, поправя и праща сам.
  const [transcribing, setTranscribing] = useState(false);
  const onFull = useRef<() => void>(() => undefined);
  const canRecord = g.features.dictation && g.connection === 'online' && micAvailable();
  const canRecordRef = useRef(canRecord);
  canRecordRef.current = canRecord;
  const recorder = useRecorder(() => onFull.current(), canRecord);
  useEffect(() => {
    if (!canRecord && recorder.recording) void recorder.cancel();
  }, [canRecord, recorder.recording, recorder.cancel]);
  const stopAndTranscribe = async () => {
    setTranscribing(true);
    try {
      const recording = await recorder.stop();
      if (!recording || !canRecordRef.current) return;
      const heard = await g.transcribe(recording.mime, recording.data);
      if (heard) setDraft((d) => appendDictation(d, heard));
    } catch (e) {
      console.warn('genesis: stop', e instanceof Error ? e.message : String(e));
      g.setError('Записът не можа да се прочете.');
    } finally {
      setTranscribing(false);
    }
  };
  onFull.current = stopAndTranscribe;
  const toggleMic = async () => {
    if (transcribing || !canRecordRef.current) return;
    if (recorder.recording) {
      await stopAndTranscribe();
      return;
    }
    g.setError('');
    const problem = await recorder.start();
    if (problem) g.setError(problem);
  };

  // Четене на глас: един отговор наведнъж; ▶ на звучащия го спира.
  const playing = usePlayingKey();
  // През ref: onSpeak остава същата функция и memo пази другите карти.
  const playingRef = useRef(playing);
  playingRef.current = playing;
  const [loadingKey, setLoadingKey] = useState<string | null>(null);
  const { speak, setError } = g;
  const speakItem = useCallback(async (key: string, text: string, toggle: boolean) => {
    if (toggle && playingRef.current === key) {
      stopPlayback();
      return;
    }
    setLoadingKey(key);
    try {
      const audio = await speak(text);
      if (audio) await playAudio(key, audio.mime, audio.data);
    } catch (e) {
      console.warn('genesis: play', e instanceof Error ? e.message : String(e));
      setError('Отговорът не можа да се пусне.');
    } finally {
      setLoadingKey((k) => (k === key ? null : k));
    }
  }, [speak, setError]);
  const onSpeak = useCallback((key: string, text: string) => {
    void speakItem(key, text, true);
  }, [speakItem]);
  useEffect(() => stopPlayback, []);

  // „Чети отговорите на глас“ — запомнено на телефона. Чете се само отговорът
  // на ход, който телефонът е видял да тече: при отваряне историята мълчи.
  const [prefs, setPrefs] = useState<Prefs>(DEFAULT_PREFS);
  useEffect(() => {
    loadPrefs().then(setPrefs);
  }, []);
  const toggleSpeakReplies = () => {
    const next = { ...prefs, speakReplies: !prefs.speakReplies };
    setPrefs(next);
    savePrefs(next);
    if (!next.speakReplies) stopPlayback();
  };
  const readFrom = useRef(0);
  const sawBusy = useRef(false);
  const speakRef = useRef(speakItem);
  speakRef.current = speakItem;
  useEffect(() => {
    // g.sending също: ход, свършил преди отговора на `send`, вече не оставя
    // busy = true (lib/busy.ts, 2026-10-27) — и без това отговорът му не се четеше.
    if (g.busy || g.sending) {
      sawBusy.current = true;
      return;
    }
    const pick = sawBusy.current && prefs.speakReplies && g.features.voice ? replyToRead(g.items, readFrom.current) : null;
    sawBusy.current = false;
    readFrom.current = lastSeqOf(g.items);
    // През ref: смяна на ▶ (нов speakItem) не бива да чете пак.
    if (pick) void speakRef.current(String(pick.seq), pick.text, false);
  }, [g.busy, g.sending, g.items, prefs.speakReplies, g.features.voice]);

  // Follow new output only while the reader is at the bottom: scrolling up to
  // read something must not be yanked back by the next tool result.
  const atBottom = useRef(true);
  const onScroll = (e: NativeSyntheticEvent<NativeScrollEvent>) => {
    const { contentOffset, contentSize, layoutMeasurement } = e.nativeEvent;
    atBottom.current = contentOffset.y + layoutMeasurement.height >= contentSize.height - 80;
  };
  const follow = () => {
    if (atBottom.current) list.current?.scrollToEnd({ animated: true });
  };

  // g.sending: второ докосване, докато първото е на път, не прави нищо (одит
  // 2026-10-11: две докосвания през 150 ms пускаха хода два пъти).
  // Снимки без текст също се пращат — компютърът пита „Какво виждаш?“.
  const submit = async () => {
    const text = trimDraft(draft);
    if ((!text && !attachments.length) || g.busy || g.sending || preparing || recorder.recording || transcribing) return;
    atBottom.current = true;
    const revision = draftRevision.current;
    await g.send(text, attachments, () => {
      // The exact receipt can arrive before or after a lost HTTP response.
      // Never erase later typing, dictation or attachment edits.
      if (draftRevision.current !== revision) return;
      setDraft('');
      setAttachments([]);
    });
  };
  const canSend = (!!trimDraft(draft) || attachments.length > 0) && !g.sending && g.connection === 'online'
    && !preparing && !recorder.recording && !transcribing;

  const [menuOpen, setMenuOpen] = useState(false);
  // The chat's own commands (remote_server.phone_command), one tap away.
  const command = (text: string) => {
    setMenuOpen(false);
    atBottom.current = true;
    g.send(text);
  };
  // „Опитай пак“ под грешката, с която свърши ходът: същото съобщение.
  // През ref — функцията остава същата и memo пази картата.
  const sendRef = useRef(g.send);
  sendRef.current = g.send;
  const retry = useCallback((text: string) => {
    atBottom.current = true;
    void sendRef.current(text);
  }, []);
  const canRetry = g.connection === 'online' && !g.busy && !g.sending;
  const doUnpair = async () => {
    setMenuOpen(false);
    await unpair();
    router.replace('/pair');
  };

  const dot = g.connection === 'online' ? theme.ok : g.connection === 'connecting' ? theme.muted : theme.danger;

  return (
    <SafeAreaView style={[styles.flex, { backgroundColor: theme.bg }]} edges={['top', 'left', 'right', 'bottom']}>
      <View style={[styles.header, { borderColor: theme.border }]}>
        <View style={styles.flex}>
          <View style={styles.hRow}>
            <Text style={[styles.hTitle, styles.flexShrink, { color: theme.text }]} numberOfLines={1}>{pairing.name}</Text>
            {g.plan ? (
              <Text accessibilityLabel="Режим план: нищо не се променя"
                style={[styles.badge, { color: theme.warn, borderColor: theme.warn }]}>⏸ план</Text>
            ) : null}
          </View>
          <View style={styles.hSub}>
            <View style={[styles.dot, { backgroundColor: dot }]} />
            <Text style={[styles.hSubText, { color: theme.muted }]} numberOfLines={1}>
              {CONNECTION_TEXT[g.connection]}{g.status?.model ? ` · ${g.status.model}` : ''}
            </Text>
          </View>
        </View>
        <Pressable accessibilityRole="button" accessibilityLabel="Меню" onPress={() => setMenuOpen((o) => !o)} hitSlop={12} style={styles.menuBtn}>
          <Text style={[styles.menuText, { color: theme.text }]}>⋯</Text>
        </Pressable>
      </View>

      {menuOpen ? (
        <View style={[styles.menu, { backgroundColor: theme.surface, borderColor: theme.border }]}>
          {g.status?.workspace ? (
            <Text style={[styles.menuInfo, { color: theme.muted }]} numberOfLines={2}>📁 {g.status.workspace}</Text>
          ) : null}
          {/* Насред хода компютърът отказва всичко тук ("busy") — „Нов
              разговор“ се предлагаше и мълчаливо не правеше нищо (одит
              2026-10-11). */}
          {g.features.voice ? (
            <MenuItem label={`Чети отговорите на глас: ${prefs.speakReplies ? 'вкл.' : 'изкл.'}`}
              onPress={() => { setMenuOpen(false); toggleSpeakReplies(); }} />
          ) : null}
          {g.busy ? null : (
            <>
              <MenuItem label="Нов разговор" onPress={() => { setMenuOpen(false); g.clear(); }} />
              <MenuItem label={g.plan ? 'Изпълни плана (/plan)' : 'Режим план (/plan)'} onPress={() => command('/plan')} />
              <MenuItem label="Върни последните промени (/undo)" onPress={() => command('/undo')} />
              <MenuItem label="Назад до съобщение (/rewind)" onPress={() => command('/rewind')} />
              <MenuItem label="По-ранни разговори (/resume)" onPress={() => command('/resume')} />
              <MenuItem label="Задачи (/todos)" onPress={() => command('/todos')} />
              <MenuItem label="Под-агенти (/agents)" onPress={() => command('/agents')} />
              <MenuItem label="Контекстът (/context)" onPress={() => command('/context')} />
              <MenuItem label="Проверка на компютъра (/doctor)" onPress={() => command('/doctor')} />
              <MenuItem label="Команди (/help)" onPress={() => command('/help')} />
            </>
          )}
          <MenuItem label="Отдвои този телефон" danger onPress={doUnpair} />
        </View>
      ) : null}

      {g.connection === 'unauthorized' ? (
        <Banner tone="danger" text="Компютърът вече не приема този телефон (нов ключ или друг компютър на адреса). Сдвои отново."
          action="Сдвои" onPress={async () => { await unpair(); router.replace('/pair'); }} />
      ) : g.connection === 'clock' ? (
        <Banner tone="warn" text="Часовниците на телефона и компютъра се разминават с над 5 минути — включи автоматичния час." />
      ) : null}

      <KeyboardAvoidingView style={styles.flex} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
        <FlatList
          ref={list}
          data={rows}
          keyExtractor={(row) => row.key}
          contentContainerStyle={styles.listBody}
          keyboardDismissMode="interactive"
          onScroll={onScroll}
          scrollEventThrottle={100}
          onContentSizeChange={follow}
          ListEmptyComponent={
            <View style={styles.empty}>
              <Text style={[styles.emptyTitle, { color: theme.text }]}>С какво да помогна?</Text>
              <Text style={[styles.emptyText, { color: theme.muted }]}>
                {g.status?.workspace ? `Работя в ${g.status.workspace}` : 'Пиши като в терминала — командите се изпълняват на компютъра.'}
              </Text>
            </View>
          }
          renderItem={({ item: row }) => {
            if (row.kind === 'work') return <WorkGroup items={row.items} live={row.live} workspace={workspace} />;
            const item = row.item;
            switch (item.kind) {
              case 'user': return <UserBubble item={item} />;
              case 'assistant': return (
                <AssistantMessage item={item} onSpeak={g.features.voice ? onSpeak : undefined}
                  speech={speechState(item.key, playing, loadingKey)} />
              );
              case 'tool': return <ToolCard item={item} workspace={workspace} />;
              case 'note': return <Note item={item} retry={canRetry ? row.retry : undefined} onRetry={retry} />;
              case 'confirm': return <ConfirmCard item={item} onAnswer={g.confirm} />;
            }
          }}
          ListFooterComponent={
            g.busy ? (
              <View style={styles.thinking}>
                <ActivityIndicator size="small" color={theme.accent} />
                <Text style={[styles.thinkingText, { color: theme.muted }]} numberOfLines={2}>{stepLabel(g.label, workspace)}</Text>
              </View>
            ) : null
          }
        />

        {g.features.voice && !g.features.dictation ? (
          <Text style={[styles.counter, { color: theme.muted }]}>Диктовката е недостъпна. Използвай текст.</Text>
        ) : null}
        {g.error ? <Text style={[styles.error, { color: theme.danger }]}>{g.error}</Text> : null}

        <TodoPanel todos={g.todos} />

        {/* Близо до тавана — колко остава; над него сървърът отказваше с
            „too_long“, а голямо поставяне даваше „server error 413“ (одит
            2026-10-11). maxLength брои UTF-16, тоест никога не пуска повече
            знаци, отколкото сървърът брои. */}
        {draft.length > MAX_MESSAGE - 2000 ? (
          <Text style={[styles.counter, { color: draft.length >= MAX_MESSAGE ? theme.danger : theme.muted }]}>
            {draft.length} / {MAX_MESSAGE} знака
          </Text>
        ) : null}

        {attachOpen && left > 0 ? (
          <AttachMenu left={left} onCamera={() => addImages(takePhoto)} onLibrary={() => addImages(() => pickFromLibrary(left))} />
        ) : null}
        <AttachmentStrip images={attachments} preparing={preparing}
          onRemove={(id) => setAttachments((cur) => cur.filter((a) => a.id !== id))} />

        <View style={[styles.composer, { borderColor: theme.border, backgroundColor: theme.surface }]}>
          {g.features.images ? (
            <Pressable accessibilityRole="button" accessibilityLabel="Прикачи снимка"
              onPress={() => setAttachOpen((o) => !o)} disabled={left <= 0 || preparing || recorder.recording}
              style={[styles.tool, { opacity: left > 0 && !preparing && !recorder.recording ? 1 : 0.4 }]}>
              <Text style={[styles.toolText, { color: theme.text }]}>{attachOpen ? '×' : '+'}</Text>
            </Pressable>
          ) : null}
          {recorder.recording ? (
            <RecordingBar durationMs={recorder.durationMs} onCancel={() => recorder.cancel()} />
          ) : (
          <TextInput
            value={draft}
            onChangeText={setDraft}
            maxLength={MAX_MESSAGE}
            placeholder={g.busy ? 'Genesis работи…' : 'Съобщение към Genesis'}
            placeholderTextColor={theme.muted}
            multiline
            style={[styles.input, { color: theme.text }]}
            onSubmitEditing={Platform.OS === 'web' ? submit : undefined}
            blurOnSubmit={false}
            accessibilityLabel="Съобщение"
          />
          )}
          {canRecord ? (
            <Pressable accessibilityRole="button"
              accessibilityLabel={recorder.recording ? 'Спри записа и го направи на текст' : 'Диктувай'}
              onPress={toggleMic} disabled={transcribing}
              style={[styles.send, { backgroundColor: recorder.recording ? theme.danger : theme.surfaceAlt }]}>
              {transcribing ? <ActivityIndicator size="small" color={theme.accent} />
                : <Text style={[styles.micText, { color: recorder.recording ? '#fff' : theme.text }]}>{recorder.recording ? '■' : '🎤'}</Text>}
            </Pressable>
          ) : null}
          {g.busy ? (
            <Pressable accessibilityRole="button" accessibilityLabel="Спри" onPress={() => g.stop()}
              style={[styles.send, { backgroundColor: theme.danger }]}>
              <Text style={styles.sendText}>■</Text>
            </Pressable>
          ) : (
            <Pressable accessibilityRole="button" accessibilityLabel="Изпрати" onPress={submit}
              disabled={!canSend}
              style={[styles.send, { backgroundColor: theme.accent, opacity: canSend ? 1 : 0.4 }]}>
              <Text style={[styles.sendText, { color: theme.accentText }]}>↑</Text>
            </Pressable>
          )}
        </View>
      </KeyboardAvoidingView>
    </SafeAreaView>
  );
}

function speechState(key: string, playing: string | null, loading: string | null): SpeakState {
  return loading === key ? 'loading' : playing === key ? 'playing' : 'idle';
}

function MenuItem({ label, onPress, danger }: { label: string; onPress: () => void; danger?: boolean }) {
  const theme = useTheme();
  return (
    <Pressable accessibilityRole="button" onPress={onPress} style={styles.menuItem}>
      <Text style={[styles.menuItemText, { color: danger ? theme.danger : theme.text }]}>{label}</Text>
    </Pressable>
  );
}

function Banner({ text, tone, action, onPress }: { text: string; tone: 'warn' | 'danger'; action?: string; onPress?: () => void }) {
  const theme = useTheme();
  const color = tone === 'danger' ? theme.danger : theme.warn;
  return (
    <View style={[styles.banner, { borderColor: color, backgroundColor: theme.surface }]}>
      <Text style={[styles.bannerText, { color: theme.text }]}>{text}</Text>
      {action ? (
        <Pressable accessibilityRole="button" onPress={onPress}>
          <Text style={[styles.bannerAction, { color }]}>{action}</Text>
        </Pressable>
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  flex: { flex: 1 },
  header: { flexDirection: 'row', alignItems: 'center', paddingHorizontal: 16, paddingVertical: 10, borderBottomWidth: StyleSheet.hairlineWidth },
  hTitle: { fontSize: 17, fontWeight: '700' },
  hRow: { flexDirection: 'row', alignItems: 'center', gap: 8 },
  flexShrink: { flexShrink: 1 },
  badge: { fontSize: 12, fontWeight: '700', borderWidth: 1, borderRadius: 8, paddingHorizontal: 6, paddingVertical: 1 },
  hSub: { flexDirection: 'row', alignItems: 'center', gap: 6, marginTop: 2 },
  hSubText: { fontSize: 12, flexShrink: 1 },
  dot: { width: 8, height: 8, borderRadius: 4 },
  menuBtn: { paddingHorizontal: 8 },
  menuText: { fontSize: 24, fontWeight: '700' },
  listBody: { padding: 16, gap: 12, flexGrow: 1 },
  empty: { flex: 1, alignItems: 'center', justifyContent: 'center', gap: 8, paddingTop: 80 },
  emptyTitle: { fontSize: 20, fontWeight: '700' },
  emptyText: { fontSize: 14, textAlign: 'center', paddingHorizontal: 24 },
  thinking: { flexDirection: 'row', alignItems: 'center', gap: 8, paddingVertical: 6 },
  thinkingText: { fontSize: 14 },
  error: { paddingHorizontal: 16, paddingBottom: 6, fontSize: 13 },
  counter: { paddingHorizontal: 18, paddingBottom: 4, fontSize: 12, textAlign: 'right' },
  composer: { flexDirection: 'row', alignItems: 'flex-end', gap: 8, margin: 10, marginTop: 0, padding: 6, paddingLeft: 14, borderRadius: 22, borderWidth: StyleSheet.hairlineWidth },
  input: { flex: 1, fontSize: 16, maxHeight: 140, paddingTop: 8, paddingBottom: 8 },
  send: { width: 36, height: 36, borderRadius: 18, alignItems: 'center', justifyContent: 'center' },
  sendText: { color: '#fff', fontSize: 18, fontWeight: '800' },
  micText: { fontSize: 17 },
  tool: { width: 32, height: 36, alignItems: 'center', justifyContent: 'center', marginLeft: -6 },
  toolText: { fontSize: 24, fontWeight: '500' },
  menu: { marginHorizontal: 12, marginTop: 8, borderRadius: 12, borderWidth: StyleSheet.hairlineWidth, paddingVertical: 4 },
  menuInfo: { fontSize: 12, paddingHorizontal: 14, paddingVertical: 8 },
  menuItem: { paddingHorizontal: 14, paddingVertical: 12 },
  menuItemText: { fontSize: 16 },
  banner: { margin: 12, marginBottom: 0, padding: 12, borderRadius: 12, borderWidth: 1, gap: 8 },
  bannerText: { fontSize: 14, lineHeight: 19 },
  bannerAction: { fontWeight: '700' },
});
