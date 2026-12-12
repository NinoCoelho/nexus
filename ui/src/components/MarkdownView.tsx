/**
 * MarkdownView — safe markdown renderer with GFM + Mermaid support.
 *
 * Renders markdown content using react-markdown with remark-gfm (tables,
 * strikethrough, task lists). Code blocks with language "mermaid" are
 * lazy-loaded and rendered as SVG diagrams via the mermaid library.
 *
 * Vault links (vault://path, plus markdown paths ending in .md) are detected
 * via asVaultPath and rendered with the shared VaultLink primitive when an
 * `onVaultLinkPreview` callback is provided. This is the central place that
 * turns vault references into clickable preview affordances — keep it here
 * instead of duplicating across surfaces.
 */

import { lazy, Suspense, useEffect, useMemo, useRef, useState, type ComponentProps } from "react";
import ReactMarkdown from "react-markdown";
import { useTranslation } from "react-i18next";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import rehypeKatex from "rehype-katex";
import "katex/dist/katex.min.css";
import { vaultRawUrl } from "../api";
import {
  VaultLink,
  asVaultPath,
  linkifyVaultPaths as linkifyVaultPathsFn,
  useVaultLinkPreviewFromContext,
  vaultUrlTransform,
} from "./vaultLink";

/**
 * Resolve a `vault://path` (or bare `vault:path`) URL to a streaming `/vault/raw`
 * URL the browser can actually load. Plain http(s) URLs and other schemes are
 * passed through unchanged. Returns `undefined` for missing input so it can
 * be spread into JSX `src`/`href` props safely.
 */
function normalizeMathDelimiters(text: string): string {
  return text.replace(/\$\$\s*\$\$/g, "$$");
}

/** Fenced-code wrapper: floats a copy button over the block. Copies the
 *  rendered text content (the code itself, not the markdown fence). The
 *  inner `pre` stays untouched, so `.asst-body pre` styling keeps applying. */
function CodeBlock({ children }: { children?: React.ReactNode }) {
  const { t } = useTranslation("chat");
  const preRef = useRef<HTMLPreElement>(null);
  const [copied, setCopied] = useState(false);

  const copy = async () => {
    const text = preRef.current?.textContent ?? "";
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1400);
    } catch {
      // clipboard may be blocked
    }
  };

  return (
    <div className="code-block">
      <pre ref={preRef}>{children}</pre>
      <button
        type="button"
        className={`code-copy-btn${copied ? " is-done" : ""}`}
        onClick={() => void copy()}
        title={copied ? t("chat:assistant.copied") : t("chat:assistant.copyCode")}
        aria-label={t("chat:assistant.copyCodeAria")}
      >
        {copied ? (
          <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round">
            <polyline points="3 8 7 12 13 4" />
          </svg>
        ) : (
          <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
            <rect x="5" y="5" width="8" height="9" rx="1.5" />
            <path d="M3 10V3a1 1 0 0 1 1-1h7" />
          </svg>
        )}
      </button>
    </div>
  );
}

function escapeCurrencyDollars(text: string): string {
  let out = "";
  let i = 0;
  while (i < text.length) {
    if (
      text[i] === "$" &&
      i + 1 < text.length &&
      /\d/.test(text[i + 1]) &&
      (i === 0 || !/[a-zA-Z]$/.test(text[i - 1]))
    ) {
      let j = i + 1;
      while (j < text.length && /[\d,.]/.test(text[j])) j++;
      if (j < text.length && /[BMKTbmkt]/.test(text[j])) {
        j++;
      }
      const candidate = text.slice(i + 1, j);
      if (/\d/.test(candidate)) {
        out += "\\$" + text.slice(i + 1, j);
        i = j;
        continue;
      }
    }
    out += text[i];
    i++;
  }
  return out;
}

function rewriteVaultMediaUrl(src: string | undefined | null): string | undefined {
  if (!src) return undefined;
  const m = src.match(/^vault:\/\/(.+)$/i) ?? src.match(/^vault:(.+)$/i);
  if (!m) return src;
  return vaultRawUrl(m[1].replace(/^\/+/, ""));
}

// ChartBlock lazy-loaded on first nexus-chart fence.
const LazyChartBlock = lazy(() => import("./ChartBlock"));

// Mermaid is ~280 kB gzipped — lazy-loaded on first diagram.
let _mermaidPromise: Promise<typeof import("mermaid").default> | null = null;
function loadMermaid() {
  if (!_mermaidPromise) {
    _mermaidPromise = import("mermaid").then((m) => {
      const mermaid = m.default;
      mermaid.initialize({
        startOnLoad: false,
        theme: "neutral",
        securityLevel: "strict",
        fontFamily: "inherit",
      });
      return mermaid;
    });
  }
  return _mermaidPromise;
}

// Mermaid v11 appends a temporary <div id="d{id}"> to document.body during
// render. On parse failure (common with streamed/partial fences) it can leak
// the bomb-icon "Syntax error in text" SVG into that orphan div. Sweep any
// element whose id starts with our render id, including the `d`-prefixed twin.
function purgeMermaidOrphans(id: string) {
  if (!id) return;
  const sel = `[id^="${CSS.escape(id)}"], [id^="${CSS.escape("d" + id)}"]`;
  document.querySelectorAll(sel).forEach((el) => {
    if (!el.closest(".mermaid-block")) el.remove();
  });
}

export function MermaidBlock({ code }: { code: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const [err, setErr] = useState<string | null>(null);
  const idRef = useRef(`m${Math.random().toString(36).slice(2, 10)}`);
  const lastRenderedRef = useRef<string | null>(null);

  useEffect(() => {
    const trimmed = code.trim();
    if (!trimmed) return;
    if (lastRenderedRef.current === trimmed) return;
    let cancelled = false;
    loadMermaid()
      .then(async (mermaid) => {
        const ok = await mermaid.parse(trimmed, { suppressErrors: true });
        if (!ok) throw new Error("invalid mermaid syntax");
        return mermaid.render(idRef.current, trimmed);
      })
      .then((res) => {
        if (cancelled || !ref.current || !res) return;
        ref.current.innerHTML = res.svg;
        lastRenderedRef.current = trimmed;
        setErr(null);
      })
      .catch((e: unknown) => {
        if (cancelled) return;
        setErr(e instanceof Error ? e.message : String(e));
      })
      .finally(() => {
        purgeMermaidOrphans(idRef.current);
      });
    return () => { cancelled = true; purgeMermaidOrphans(idRef.current); };
  }, [code]);

  useEffect(() => {
    return () => { purgeMermaidOrphans(idRef.current); };
  }, []);

  if (err) {
    return (
      <pre className="mermaid-error">
        <code>{`mermaid error: ${err}\n\n${code}`}</code>
      </pre>
    );
  }
  return <div ref={ref} className="mermaid-block" />;
}

type Props = {
  children: string;
  components?: ComponentProps<typeof ReactMarkdown>["components"];
  urlTransform?: ComponentProps<typeof ReactMarkdown>["urlTransform"];
  /** When set, vault links route to this preview handler instead of opening
   *  in a new tab. Without it, vault links still render as a styled link but
   *  the preview button is disabled. */
  onVaultLinkPreview?: (path: string) => void;
  /** Auto-wrap bare vault paths like `notes/foo.md` as proper markdown links
   *  before rendering. Off by default — useful for chat/agent output where
   *  unwrapped paths are common, off for generic markdown bodies. */
  linkifyVaultPaths?: boolean;
  /** Notified when an embedded ```nexus-chart``` fence fails to render — the
   *  callsite can swap in a friendlier "couldn't render that, want to refine
   *  the prompt?" UI instead of showing raw error text. */
  onChartError?: (message: string) => void;
  /** When true, mermaid/nexus-chart blocks are shown as placeholders to avoid
   *  rendering incomplete content during streaming. */
  streaming?: boolean;
};

export default function MarkdownView({
  children,
  components,
  urlTransform,
  onVaultLinkPreview,
  linkifyVaultPaths,
  onChartError,
  streaming,
}: Props) {
  const ctxPreview = useVaultLinkPreviewFromContext();
  const previewHandler = onVaultLinkPreview ?? ctxPreview ?? undefined;
  const processed = useMemo(() => {
    let t = children;
    t = escapeCurrencyDollars(t);
    t = normalizeMathDelimiters(t);
    if (linkifyVaultPaths) t = linkifyVaultPathsFn(t);
    return t;
  }, [children, linkifyVaultPaths]);

  const mdComponents = useMemo(
    () =>
      ({
        img: ({ src, alt, ...rest }: React.ImgHTMLAttributes<HTMLImageElement> & { src?: string }) => {
          const url = rewriteVaultMediaUrl(typeof src === "string" ? src : undefined);
          return <img src={url} alt={alt ?? ""} {...rest} />;
        },
        pre: ({ children: preChildren }: React.HTMLAttributes<HTMLPreElement> & { children?: React.ReactNode }) => (
          <CodeBlock>{preChildren}</CodeBlock>
        ),
        code: ({
          className,
          children: codeChildren,
          ...rest
        }: React.HTMLAttributes<HTMLElement> & { children?: React.ReactNode }) => {
          const match = /language-([\w-]+)/.exec(className || "");
          const lang = match?.[1];
          const raw = String(codeChildren ?? "");
          if (lang === "mermaid") {
            if (streaming || !raw.trim()) {
              return <div className="mermaid-block mermaid-block--loading" />;
            }
            return <MermaidBlock code={raw.replace(/\n$/, "")} />;
          }
          if (lang === "nexus-chart") {
            if (streaming) {
              return <span className="mermaid-block" />;
            }
            return (
              <Suspense fallback={<span className="mermaid-block" />}>
                <LazyChartBlock code={raw.replace(/\n$/, "")} onError={onChartError} />
              </Suspense>
            );
          }
          return (
            <code className={className} {...rest}>
              {codeChildren}
            </code>
          );
        },
        a: ({
          href,
          children: linkChildren,
          ...rest
        }: React.AnchorHTMLAttributes<HTMLAnchorElement> & { children?: React.ReactNode }) => {
          const vaultPath = asVaultPath(href ?? "");
          if (vaultPath) {
            return (
              <VaultLink path={vaultPath} onPreview={previewHandler}>
                {linkChildren}
              </VaultLink>
            );
          }
          if (!href) {
            return <span {...rest}>{linkChildren}</span>;
          }
          return (
            <a href={href} target="_blank" rel="noopener noreferrer" {...rest}>
              {linkChildren}
            </a>
          );
        },
        ...components,
      }) as ComponentProps<typeof ReactMarkdown>["components"],
    [onChartError, previewHandler, components],
  );

  return (
    <ReactMarkdown
      remarkPlugins={[remarkGfm, remarkMath]}
      rehypePlugins={[[
        rehypeKatex,
        { strict: (code: string) => code === "mathVsTextAccents" ? "ignore" : "warn" },
      ]]}
      urlTransform={urlTransform ?? vaultUrlTransform}
      components={mdComponents}
    >
      {processed}
    </ReactMarkdown>
  );
}
