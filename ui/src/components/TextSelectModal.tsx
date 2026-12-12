/**
 * TextSelectModal — pick part of a message's raw text and copy it.
 *
 * The full text sits in a read-only textarea: highlight any portion with
 * the mouse (native selection) and hit "Copy selection", or take the
 * whole thing with "Copy all". Backdrop and Escape close it.
 */

import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import "./Modal.css";
import "./TextSelectModal.css";

interface Props {
  text: string;
  onClose: () => void;
}

export default function TextSelectModal({ text, onClose }: Props) {
  const { t } = useTranslation("chat");
  const areaRef = useRef<HTMLTextAreaElement>(null);
  const [hasSelection, setHasSelection] = useState(false);
  const [copied, setCopied] = useState<"selection" | "all" | null>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  const flash = (which: "selection" | "all") => {
    setCopied(which);
    setTimeout(() => setCopied(null), 1400);
  };

  const trackSelection = () => {
    const ta = areaRef.current;
    setHasSelection(!!ta && ta.selectionEnd !== ta.selectionStart);
  };

  const copySelection = async () => {
    const ta = areaRef.current;
    const picked = ta ? ta.value.slice(ta.selectionStart, ta.selectionEnd) : "";
    if (!picked) return;
    try {
      await navigator.clipboard.writeText(picked);
      flash("selection");
    } catch {
      // clipboard may be blocked
    }
  };

  const copyAll = async () => {
    try {
      areaRef.current?.select();
      await navigator.clipboard.writeText(text);
      flash("all");
    } catch {
      // clipboard may be blocked
    }
  };

  const label = (which: "selection" | "all", base: string) =>
    copied === which ? t("chat:assistant.copied") : base;

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-dialog text-select-dialog" onClick={(e) => e.stopPropagation()}>
        <div className="modal-title">{t("chat:assistant.selectTitle")}</div>
        <textarea
          ref={areaRef}
          className="text-select-area"
          readOnly
          defaultValue={text}
          spellCheck={false}
          onSelect={trackSelection}
          onKeyUp={trackSelection}
          onMouseUp={trackSelection}
          onFocus={(e) => e.target.select()}
        />
        <div className="modal-actions text-select-actions">
          <button className="modal-btn" onClick={onClose}>
            {t("chat:assistant.selectClose")}
          </button>
          <button
            className="modal-btn"
            disabled={!hasSelection}
            onClick={() => void copySelection()}
          >
            {label("selection", t("chat:assistant.selectCopySelection"))}
          </button>
          <button
            className="modal-btn modal-btn--primary"
            onClick={() => void copyAll()}
          >
            {label("all", t("chat:assistant.selectCopyAll"))}
          </button>
        </div>
      </div>
    </div>
  );
}
