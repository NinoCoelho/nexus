/**
 * InputBar — the bottom input area for the chat view.
 *
 * Features:
 *   - Multi-line textarea (Shift+Enter for newline, Enter to send)
 *   - Model selector dropdown (when multiple models are available)
 *   - Vault file attachment via drag-and-drop or the "+" button
 *   - Stop button (replaces send while a turn is in-flight)
 *
 * Attachments are resolved to vault:// URLs before being sent;
 * the agent receives them as markdown links in the user message.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Eraser } from "lucide-react";
import { transcribeVaultAudio, uploadVaultFiles, type SlashCommand } from "../../api";
import { sounds } from "../../hooks/useSounds";
import { looksLikeSpeech } from "../../lib/speechDetect";
import { findSecrets, type SecretMatch } from "../../lib/secretPatterns";
import { unlockAudioForIOS } from "../../lib/iosAudioUnlock";
import { useToast } from "../../toast/ToastProvider";
import MentionPicker, { type MentionItem, type MentionPickerHandle } from "../MentionPicker";
import SecretPicker, { type SecretPickerHandle } from "../SecretPicker";
import SlashCommandPicker, { type SlashPickerHandle } from "../SlashCommandPicker";
import "../InputBar.css";
import { useAudioRecorder } from "./useAudioRecorder";
import { useMentionPicker } from "./useMentionPicker";
import { useSecretPicker } from "./useSecretPicker";
import { useSlashPicker } from "./useSlashPicker";
import AttachmentsBar from "./AttachmentsBar";
import ModelBadge from "./ModelBadge";
import RecordingIndicator from "./RecordingIndicator";
import SecretDetectedDialog from "./SecretDetectedDialog";

interface AttachedFile {
  name: string;
  vaultPath: string;
}

interface ExtraAttachment extends AttachedFile {
  /** Optional explicit mime type. Forces backend routing for ambiguous
   * extensions — voice memos use ``audio/webm`` because ``.webm`` would
   * otherwise sniff to ``video/webm`` and skip the audio transcription
   * branch in ``materialize_message``. */
  mimeType?: string;
}

interface SendOptions {
  text?: string;
  inPlace?: boolean;
  bypassSecretGuard?: boolean;
  extraAttachments?: ExtraAttachment[];
  /** "voice" when the user dictated this turn (hold-to-record). The backend
   * uses this signal to decide whether to fire spoken acknowledgments. */
  inputMode?: "voice" | "text";
}

interface Props {
  value: string;
  onChange: (v: string) => void;
  onSend: (override?: string | SendOptions) => void;
  disabled: boolean;
  busy?: boolean;
  onStop?: () => void;
  attachments?: AttachedFile[];
  onAttachmentsChange?: (files: AttachedFile[]) => void;
  /** Messages queued for mid-turn injection while the agent processes. */
  queued?: { qid?: string; text: string }[];
  onRemoveQueued?: (qid: string) => void;
  models?: string[];
  selectedModel?: string;
  onModelChange?: (model: string) => void;
  /** Change the subject: archive this conversation, start a fresh thread.
   * Undefined hides the button (no session, read-only, or mid-turn). */
  onClearContext?: () => void;
}

export default function InputBar({
  value,
  onChange,
  onSend,
  disabled,
  busy,
  onStop,
  attachments,
  onAttachmentsChange,
  queued,
  onRemoveQueued,
  models,
  selectedModel,
  onModelChange,
  onClearContext,
}: Props) {
  const { t } = useTranslation("chat");
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const mentionRef = useRef<MentionPickerHandle>(null);
  const secretRef = useRef<SecretPickerHandle>(null);
  const slashRef = useRef<SlashPickerHandle>(null);
  const toast = useToast();

  const [uploading, setUploading] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  // Deadline (epoch ms) of the recorder's "about to send" grace countdown;
  // null while recording normally. Drives the countdown UI.
  const [endingDeadline, setEndingDeadline] = useState<number | null>(null);
  const [conversationMode, setConversationMode] = useState(false);
  // ``pendingSecret`` parks a send while the user decides what to do with a
  // secret-shaped substring. ``pendingSendText`` carries the exact text we
  // were about to send so "Send anyway" doesn't lose attachments or
  // transcribed audio merged in by the caller.
  const [pendingSecret, setPendingSecret] = useState<SecretMatch | null>(null);
  const [pendingSendText, setPendingSendText] = useState<string>("");

  // Local draft decouples typing from the global chatStates Map: keystrokes
  // update only this local state (no app-wide re-render per keypress), and we
  // push the draft back up on a ~300ms debounce so per-session drafts still
  // survive session switches and reloads. `value` remains the source of truth
  // and is adopted whenever it changes externally (session switch, rollback
  // restore, clear-after-send, vault dispatch seed). Send paths pass `draft`
  // explicitly as the onSend override so the parent never reads a stale
  // `state.input` that hasn't caught up to the latest keystrokes.
  const [draft, setDraft] = useState(value);
  // Last value we pushed up via onChange. When the parent echoes it back as
  // the `value` prop we must NOT re-adopt: the user may have typed more
  // between the debounce fire and the parent re-render landing, and blindly
  // running setDraft(value) would drop those characters. This is the
  // "some keys fail, I have to type them again" symptom — the echo clobbers
  // typed-ahead input, and the window widens under load (the lag you still
  // see) because the parent re-render is delayed.
  const lastPushedRef = useRef(value);
  // onChange identity changes on session switch (handleInputChange closes
  // over activeKey). We force-adopt on identity change so an un-pushed draft
  // from session A can't leak into session B even when both values match.
  const adoptedOnChangeRef = useRef(onChange);
  // Adopt external value changes — session switch, rollback restore,
  // clear-after-send, vault dispatch seed — but skip echoes of our own
  // debounced push to avoid clobbering typed-ahead characters.
  useEffect(() => {
    if (onChange !== adoptedOnChangeRef.current) {
      adoptedOnChangeRef.current = onChange;
      setDraft(value);
      lastPushedRef.current = value;
      return;
    }
    if (value === lastPushedRef.current) return;
    setDraft(value);
    lastPushedRef.current = value;
  }, [value, onChange]);
  // Debounced upward sync — persists the draft so per-session drafts survive
  // session switches and reloads, without a global re-render per keystroke.
  // Reads the latest committed value via a ref at fire time so a pending timer
  // can't write a stale draft into a session the user already switched away
  // from (where `value` and `draft` were both reset by the adopt effect above).
  const valueRef = useRef(value);
  valueRef.current = value;
  useEffect(() => {
    const t = setTimeout(() => {
      if (draft !== valueRef.current) {
        lastPushedRef.current = draft;
        onChange(draft);
      }
    }, 300);
    return () => clearTimeout(t);
  }, [draft, onChange]);

  // Intercepts onSend with the secret guard. Returns true when send proceeded
  // (or was queued); false when it was blocked pending the modal.
  const guardedSend = (textToCheck: string, doSend: () => void): boolean => {
    const matches = findSecrets(textToCheck);
    if (matches.length === 0) {
      doSend();
      return true;
    }
    setPendingSecret(matches[0]);
    setPendingSendText(textToCheck);
    return false;
  };

  const { recording, audio, setAudio, levels, seconds, startRecording, stopRecording, cancelRecording, clearAudio } = useAudioRecorder();

  const conversationModeRef = useRef(conversationMode);
  conversationModeRef.current = conversationMode;
  const transcribingRef = useRef(transcribing);
  transcribingRef.current = transcribing;

  const handleCancelRecording = useCallback(() => {
    cancelRecording();
    setEndingDeadline(null);
    setConversationMode(false);
  }, [cancelRecording]);

  const { mention, setMention, mentionResults, mentionLoading, bots: mentionBots, detectMention, insertMention, insertBotMention } = useMentionPicker(draft, setDraft);
  const { secret, setSecret, secretResults, detectSecret, insertSecret } = useSecretPicker(draft, setDraft);
  const { slash, setSlash, commands: slashCommands } = useSlashPicker(draft);

  const insertSlashCommand = (cmd: SlashCommand) => {
    // Replace the leading "/<query>" with "/<name>" and (if the command takes
    // args) leave a trailing space so the user can type the args directly.
    const trailing = cmd.args_hint ? " " : "";
    const next = `/${cmd.name}${trailing}`;
    setDraft(next);
    setSlash(null);
    requestAnimationFrame(() => {
      const el = textareaRef.current;
      if (el) {
        el.focus();
        el.setSelectionRange(next.length, next.length);
        el.style.height = "auto";
        el.style.height = `${Math.min(el.scrollHeight, 144)}px`;
      }
    });
  };

  const hasContent = draft.trim().length > 0 || (attachments && attachments.length > 0) || !!audio;

  const adjust = () => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 144)}px`;
  };

  // Re-fit the textarea whenever the draft changes — this is what shrinks the
  // box back to a single row after a successful send (the parent clears `value`
  // to "" which propagates into `draft` via the sync effect, but we keep the
  // imperative height set on the last keystroke).
  useEffect(() => { adjust(); }, [draft]);

  const handleTextChange = (text: string) => {
    setDraft(text);
    const caret = textareaRef.current?.selectionStart ?? text.length;
    setMention(detectMention(text, caret));
    setSecret(detectSecret(text, caret));
  };

  const handleSelectionChange = () => {
    const el = textareaRef.current;
    if (!el) return;
    const caret = el.selectionStart ?? 0;
    setMention(detectMention(el.value, caret));
    setSecret(detectSecret(el.value, caret));
  };

  // Only re-detect mention/secret on caret-movement keys. Character keys are
  // already handled by onChange above; re-running detection on every keyup
  // would trigger an extra setState (and thus an extra render) per keystroke.
  const handleKeyUp = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    switch (e.key) {
      case "ArrowLeft":
      case "ArrowRight":
      case "ArrowUp":
      case "ArrowDown":
      case "Home":
      case "End":
        handleSelectionChange();
        break;
    }
  };

  const retryFollowUpRef = useRef<() => void>(() => {});

  const uploadAudioAndSend = async (blob: Blob, urlToRevoke?: string) => {
    try {
      const rawMime = (blob.type || "audio/webm").split(";")[0].trim();
      const extByMime: Record<string, string> = {
        "audio/webm": "webm",
        "audio/ogg": "ogg",
        "audio/mp4": "m4a",
        "audio/mpeg": "mp3",
        "audio/wav": "wav",
        "audio/x-wav": "wav",
      };
      const ext = extByMime[rawMime] || "webm";
      const stamp = new Date().toISOString().replace(/[:T]/g, "-").replace(/\..*/, "");
      const file = new File([blob], `voice-${stamp}.${ext}`, { type: rawMime });
      const result = await uploadVaultFiles([file], "uploads/voice");
      const newAttachments: ExtraAttachment[] = result.uploaded.map((f) => ({
        name: f.path.split("/").pop() ?? f.path,
        vaultPath: f.path,
        mimeType: rawMime,
      }));
      if (newAttachments.length === 0) {
        toast.error(t("chat:input.uploadFailed"));
        return;
      }

      const vaultPath = newAttachments[0].vaultPath;
      let transcript = "";
      try {
        const r = await transcribeVaultAudio(vaultPath);
        transcript = r.text ?? "";
        if (!looksLikeSpeech(transcript)) {
          toast.info("I couldn\u2019t understand. Please try again.");
          if (conversationModeRef.current) {
            setTimeout(() => retryFollowUpRef.current(), 300);
          }
          return;
        }
      } catch {
        // Transcription check failed — send anyway, let the backend handle it.
      }

      const typed = draft.trim() || transcript.trim();
      setDraft("");
      onSend({ text: typed, extraAttachments: newAttachments, inputMode: "voice" });
    } catch (err) {
      toast.error(t("chat:input.uploadFailed"), { detail: err instanceof Error ? err.message : undefined });
    } finally {
      if (urlToRevoke) URL.revokeObjectURL(urlToRevoke);
      setTranscribing(false);
    }
  };

  // Legacy path: keyboard-only Enter on a stored audio attachment. Now uploads
  // the staged blob the same way the live recording flow does, so behavior
  // stays consistent if `audio` ever lands in state via a future entry point.
  const runTranscribeAndSend = async () => {
    if (!audio) return;
    const { blob, url } = audio;
    setAudio(null);
    await uploadAudioAndSend(blob, url);
  };

  // Stop the current recording and immediately upload + send the result.
  // The audio rides as a chat attachment; the backend transcribes inline as
  // part of preparing the model call (see multimodal.materialize_message),
  // so the user perceives "recording → message in chat" with no separate
  // transcribe round-trip and no input-bar pill.
  const stopRecordingAndSend = () => {
    if (transcribing) return;
    setTranscribing(true);
    setEndingDeadline(null);
    setConversationMode(true);
    sounds.micSilence();
    stopRecording({
      onComplete: (a) => { void uploadAudioAndSend(a.blob, a.url); },
    });
  };

  const stopRecordingAndSendRef = useRef(stopRecordingAndSend);
  stopRecordingAndSendRef.current = stopRecordingAndSend;

  const handleSilenceTimeout = useCallback(() => {
    stopRecordingAndSendRef.current();
  }, []);

  // Pause-tolerant endpointing: when the adaptive silence window elapses
  // the recorder enters a cancellable countdown instead of sending. The
  // deadline drives the countdown UI; speaking cancels it and the SAME
  // recording continues (pauses never truncate the utterance).
  const handleEndingStart = useCallback((graceMs: number) => {
    setEndingDeadline(Date.now() + graceMs);
  }, []);

  const handleEndingCancel = useCallback(() => {
    setEndingDeadline(null);
  }, []);

  const handleFollowUpTimeout = useCallback(() => {
    setConversationMode(false);
  }, []);

  retryFollowUpRef.current = () => {
    setConversationMode(true);
    openFollowUpMic();
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (mention && mentionRef.current?.handleKey(e)) return;
    if (secret && secretRef.current?.handleKey(e)) return;
    if (slash && slashRef.current?.handleKey(e)) return;
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      if (disabled || transcribing) return;
      if (audio) { void runTranscribeAndSend(); return; }
      if (hasContent) {
        setConversationMode(false);
        guardedSend(draft, () => { setDraft(""); onSend(draft); });
      }
    }
  };

  const handleFileSelect = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const fileList = e.target.files;
    if (!fileList || fileList.length === 0) return;
    setUploading(true);
    try {
      const result = await uploadVaultFiles(Array.from(fileList), "uploads");
      const newAttachments = result.uploaded.map((f) => ({
        name: f.path.split("/").pop() ?? f.path,
        vaultPath: f.path,
      }));
      onAttachmentsChange?.([...(attachments ?? []), ...newAttachments]);
    } catch (err) {
      toast.error(t("chat:input.uploadFailed"), { detail: err instanceof Error ? err.message : undefined });
    } finally {
      setUploading(false);
    }
    e.target.value = "";
    setMenuOpen(false);
  };

  const removeAttachment = (idx: number) => {
    const next = [...(attachments ?? [])];
    next.splice(idx, 1);
    onAttachmentsChange?.(next);
  };

  useEffect(() => {
    if (!menuOpen) return;
    const handler = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) setMenuOpen(false);
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [menuOpen]);

  // Voice-button gesture state. The button supports two flows:
  //   - tap → starts recording; a second tap stops + sends.
  //   - press-and-hold → records while held; release stops + sends.
  // We discriminate at pointerup: a release within HOLD_THRESHOLD_MS of
  // pointerdown is treated as a tap (recording stays on); anything longer is
  // a hold (auto-send on release).
  const HOLD_THRESHOLD_MS = 250;
  const pressStartedAtRef = useRef<number | null>(null);
  const tapModeRef = useRef(false);

  const handleActionClick = () => {
    if (busy && onStop) { onStop(); return; }
    if (recording) return;
    if (transcribing) return;
    if (audio) { void runTranscribeAndSend(); return; }
    if (hasContent) {
      setConversationMode(false);
      guardedSend(draft, () => { setDraft(""); onSend(draft); });
      return;
    }
    tapModeRef.current = true;
    unlockAudioForIOS();
    void startRecording({
      onSilenceTimeout: handleSilenceTimeout,
      onEndingStart: handleEndingStart,
      onEndingCancel: handleEndingCancel,
    });
  };

  const handleActionPointerDown = (e: React.PointerEvent<HTMLButtonElement>) => {
    if (e.button !== 0) return;
    if (busy || transcribing) return;
    if (hasContent || audio) return;
    if (recording && tapModeRef.current) {
      e.preventDefault();
      tapModeRef.current = false;
      pressStartedAtRef.current = null;
      stopRecordingAndSend();
      return;
    }
    if (recording) return;
    e.preventDefault();
    pressStartedAtRef.current = Date.now();
    tapModeRef.current = false;
    unlockAudioForIOS();
    void startRecording({
      onSilenceTimeout: handleSilenceTimeout,
      onEndingStart: handleEndingStart,
      onEndingCancel: handleEndingCancel,
    });
  };

  const handleActionPointerUp = () => {
    const startedAt = pressStartedAtRef.current;
    if (startedAt == null) return;
    pressStartedAtRef.current = null;
    const elapsed = Date.now() - startedAt;
    if (elapsed >= HOLD_THRESHOLD_MS) {
      stopRecordingAndSend();
    } else {
      tapModeRef.current = true;
    }
  };

  const turnDoneRef = useRef(true);
  const pendingMicReopenRef = useRef(false);
  const prevBusyRef = useRef(busy);

  const openFollowUpMic = useCallback(() => {
    if (transcribingRef.current || recording) return;
    if (!conversationModeRef.current) return;
    sounds.micReady();
    void startRecording({
      onSilenceTimeout: handleSilenceTimeout,
      onEndingStart: handleEndingStart,
      onEndingCancel: handleEndingCancel,
      followUpMode: true,
      onFollowUpTimeout: handleFollowUpTimeout,
    });
  }, [startRecording, handleSilenceTimeout, handleFollowUpTimeout, recording]);

  useEffect(() => {
    if (busy) {
      turnDoneRef.current = false;
      pendingMicReopenRef.current = false;
    }
    if (prevBusyRef.current && !busy) {
      turnDoneRef.current = true;
      if (pendingMicReopenRef.current) {
        pendingMicReopenRef.current = false;
        openFollowUpMic();
      }
    }
    prevBusyRef.current = busy;
  }, [busy, openFollowUpMic]);

  useEffect(() => {
    const handler = (e: Event) => {
      const kind = (e as CustomEvent).detail?.kind;
      if (kind !== "complete") return;
      if (!conversationModeRef.current) return;
      if (transcribingRef.current || recording) return;
      if (turnDoneRef.current) {
        openFollowUpMic();
      } else {
        pendingMicReopenRef.current = true;
      }
    };
    window.addEventListener("nexus:voice-ack-done", handler);
    return () => window.removeEventListener("nexus:voice-ack-done", handler);
  }, [openFollowUpMic]);

  const isStop = busy || recording;
  // The badge must stay visible while the input has content — hiding it on
  // the first keystroke made the model picker unreachable mid-composition.
  // Render it whenever models exist, even with an empty selection, so the
  // picker is always reachable (a missing selectedModel used to hide it).
  const showModelBadge = !!models && models.length > 0;

  return (
    <div className="input-bar-wrapper">
      {queued && queued.length > 0 && (
        <div className="queue-bar">
          {queued.map((q, i) => (
            <span className="queue-chip" key={q.qid ?? `qidx-${i}`}>
              <span className="queue-chip-text">{q.text}</span>
              {q.qid && onRemoveQueued ? (
                <button
                  className="queue-chip-x"
                  onClick={() => onRemoveQueued(q.qid as string)}
                  aria-label={t("chat:input.queueRemove")}
                  title={t("chat:input.queueRemove")}
                >
                  <svg width="10" height="10" viewBox="0 0 10 10" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round">
                    <line x1="2" y1="2" x2="8" y2="8" />
                    <line x1="8" y1="2" x2="2" y2="8" />
                  </svg>
                </button>
              ) : (
                <span className="queue-chip-spinner" aria-hidden="true" />
              )}
            </span>
          ))}
        </div>
      )}
      <AttachmentsBar
        attachments={attachments}
        audio={audio}
        transcribing={transcribing}
        onRemoveAttachment={removeAttachment}
        onClearAudio={clearAudio}
      />
      <div className="input-bar-positioner">
        {mention && (
          <MentionPicker
            ref={mentionRef}
            results={mentionResults}
            loading={mentionLoading}
            bots={mentionBots}
            activeQuery={mention.query}
            onSelectItem={(item: MentionItem) => {
              if (item.kind === "bot") insertBotMention(item.bot, textareaRef);
              else insertMention(item.node, textareaRef);
            }}
            onClose={() => setMention(null)}
          />
        )}
        {secret && !mention && (
          <SecretPicker
            ref={secretRef}
            results={secretResults}
            onSelect={(name) => insertSecret(name, textareaRef)}
            onClose={() => setSecret(null)}
          />
        )}
        {slash && !mention && !secret && (
          <SlashCommandPicker
            ref={slashRef}
            results={slashCommands}
            onSelect={insertSlashCommand}
            onClose={() => setSlash(null)}
          />
        )}
        <div className="input-bar">
          <div className="input-bar-left">
            <button
              className="input-icon-btn"
              onClick={() => fileInputRef.current?.click()}
              disabled={disabled || uploading || busy}
              aria-label={t("chat:input.uploadFileAria")}
              title={t("chat:input.uploadFile")}
            >
              <svg width="18" height="18" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round">
                <path d="M3 14v3a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-3" />
                <polyline points="7,8 10,4 13,8" />
                <line x1="10" y1="4" x2="10" y2="14" />
              </svg>
            </button>
          </div>
          {recording ? (
            <RecordingIndicator
              levels={levels}
              seconds={seconds}
              onCancel={handleCancelRecording}
              endingAt={endingDeadline}
            />
          ) : (
            <textarea
              ref={textareaRef}
              className="input-textarea"
              rows={1}
              placeholder={t("chat:input.placeholder")}
              value={draft}
              onChange={(e) => handleTextChange(e.target.value)}
              onKeyDown={handleKeyDown}
              onKeyUp={handleKeyUp}
              onClick={handleSelectionChange}
              onBlur={() => setTimeout(() => { setMention(null); setSecret(null); }, 120)}
              disabled={disabled}
            />
          )}
          {showModelBadge && (
            <ModelBadge
              selectedModel={selectedModel ?? ""}
              models={models}
              menuOpen={menuOpen}
              menuRef={menuRef}
              onToggleMenu={() => setMenuOpen((o) => !o)}
              onSelectModel={(m) => { onModelChange?.(m); setMenuOpen(false); }}
            />
          )}
          <button
            className={`input-send-btn${isStop ? " input-stop-btn" : ""}${!hasContent && !isStop ? " input-send-btn--mic" : ""}`}
            onClick={handleActionClick}
            onPointerDown={handleActionPointerDown}
            onPointerUp={handleActionPointerUp}
            onPointerLeave={handleActionPointerUp}
            onPointerCancel={handleActionPointerUp}
            disabled={disabled && !busy}
            aria-label={isStop ? t("chat:input.stop") : hasContent ? t("chat:input.send") : t("chat:input.voiceMessage")}
          >
            {isStop ? (
              <svg width="18" height="18" viewBox="0 0 20 20" fill="currentColor" stroke="none">
                <rect x="5" y="5" width="10" height="10" rx="1.5" />
              </svg>
            ) : hasContent ? (
              <svg width="18" height="18" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round">
                <line x1="10" y1="17" x2="10" y2="4" />
                <polyline points="4,10 10,4 16,10" />
              </svg>
            ) : (
              <svg width="18" height="18" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round">
                <rect x="7" y="2" width="6" height="10" rx="3" />
                <path d="M4 10a6 6 0 0 0 12 0" />
                <line x1="10" y1="16" x2="10" y2="19" />
                <line x1="7" y1="19" x2="13" y2="19" />
              </svg>
            )}
          </button>
          {onClearContext && (
            <button
              className="input-icon-btn input-clear-btn"
              onClick={onClearContext}
              aria-label="Clear context — archive this conversation and start a fresh one"
              title="Clear context — archive this conversation and start a fresh one (the assistant keeps a summary memory)"
            >
              <Eraser size={16} strokeWidth={1.75} />
            </button>
          )}
        </div>
      </div>
      <input
        ref={fileInputRef}
        type="file"
        multiple
        style={{ display: "none" }}
        onChange={(e) => void handleFileSelect(e)}
      />
      {pendingSecret && (
        <SecretDetectedDialog
          detected={pendingSecret.value}
          onCancel={() => {
            setPendingSecret(null);
            setPendingSendText("");
            textareaRef.current?.focus();
          }}
          onSendAnyway={() => {
            const textToSend = pendingSendText;
            setPendingSecret(null);
            setPendingSendText("");
            setDraft("");
            // Always pass the parked text explicitly — the parent's
            // `state.input` may lag behind the local draft because typing no
            // longer propagates on every keystroke.
            onSend({ text: textToSend, bypassSecretGuard: true });
          }}
          onSaveAsCredential={(name) => {
            // Replace every occurrence of the matched secret in the
            // textarea with the placeholder, then close the modal.
            const replaced = pendingSendText.replaceAll(
              pendingSecret.value,
              `$${name}`,
            );
            setPendingSecret(null);
            setPendingSendText("");
            setDraft(replaced);
            // Don't auto-send — the user might want to review the message
            // with the placeholder in place before pressing send again.
            textareaRef.current?.focus();
          }}
        />
      )}
    </div>
  );
}
