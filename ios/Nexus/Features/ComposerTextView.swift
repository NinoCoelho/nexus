import SwiftUI
import UIKit
import UniformTypeIdentifiers

/// UITextView-based composer line, replacing the stock SwiftUI TextField.
///
/// Why: the system Paste callout on a plain TextField silently drops
/// non-text clipboard contents. Here the paste gesture is intercepted:
/// images (screenshot), videos and files (Copy in the Files app) on the
/// clipboard are routed to attachment staging, while text-only paste keeps
/// the stock insertion. The return key inserts a newline — drafts are
/// multiline and sending belongs to the send button.
///
/// Sizing: `sizeThatFits` answers with the height that fits the *proposed*
/// width. Without it, SwiftUI falls back to the text view's intrinsic
/// size, which (with scrolling off) is the width of the longest unwrapped
/// line — the whole composer row would then grow past the screen instead
/// of word-wrapping. Growth is capped at `maxLines`; a taller draft scrolls
/// internally with the caret kept visible.
struct ComposerTextView: UIViewRepresentable {

    @Binding var text: String
    var placeholder: String
    var disabled: Bool
    /// Paste carried a non-text item — stage it as an attachment.
    var onPasteAttachment: () -> Void
    /// Current ideal height, pushed up so SwiftUI can size the frame (the
    /// representable is re-measured only on layout passes — typing notifies
    /// through this callback instead).
    var onHeightChange: (CGFloat) -> Void
    /// Editing focus changed — the composer draws an active ring.
    var onFocusChange: (Bool) -> Void

    /// Growth ceiling for the composer, in text lines. Beyond that the
    /// draft scrolls internally instead of covering the transcript.
    static let maxLines = 3
    /// Floor: one line of text.
    static let minHeight: CGFloat = 22

    static func maxLinesHeight(for tv: UITextView) -> CGFloat {
        let lineHeight = tv.font?.lineHeight ?? 20
        return CGFloat(maxLines) * ceil(lineHeight)
    }

    /// Height that fits the content in `width` under the composer rules:
    /// at least one line, at most `maxLines`.
    static func fittingHeight(for tv: UITextView, width: CGFloat) -> CGFloat {
        let fit = tv.sizeThatFits(
            CGSize(width: width, height: .greatestFiniteMagnitude)
        ).height
        return min(max(fit, minHeight), maxLinesHeight(for: tv))
    }

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    func makeUIView(context: Context) -> AttachPasteTextView {
        let tv = AttachPasteTextView()
        tv.font = .systemFont(ofSize: 17)
        tv.backgroundColor = .clear
        tv.isScrollEnabled = false
        tv.textContainerInset = .zero
        tv.textContainer.lineFragmentPadding = 0
        // Dragging past the composer puts the keyboard away (standard
        // transcript-with-draft behavior).
        tv.keyboardDismissMode = .interactive
        tv.delegate = context.coordinator
        tv.onPasteAttachment = { context.coordinator.parent.onPasteAttachment() }

        let label = UILabel()
        label.text = placeholder
        label.font = .systemFont(ofSize: 17)
        label.textColor = UIColor.placeholderText
        label.translatesAutoresizingMaskIntoConstraints = false
        label.tag = ComposerTextView.placeholderTag
        tv.addSubview(label)
        NSLayoutConstraint.activate([
            label.topAnchor.constraint(equalTo: tv.topAnchor, constant: 2),
            label.leadingAnchor.constraint(equalTo: tv.leadingAnchor),
        ])
        return tv
    }

    func updateUIView(_ tv: AttachPasteTextView, context: Context) {
        context.coordinator.parent = self
        // Programmatic clears (send resets the draft) must reflect; echo
        // updates from typing are no-ops because the strings already match.
        if tv.text != text {
            tv.text = text
            context.coordinator.syncPlaceholder(tv)
            context.coordinator.fitHeight(tv)
        }
        tv.isUserInteractionEnabled = !disabled
        tv.isEditable = !disabled
        tv.alpha = disabled ? 0.5 : 1
    }

    /// Deterministic sizing (iOS 16+): report the fitting height for the
    /// proposed width instead of letting SwiftUI read the text view's
    /// intrinsic size — the intrinsic path is what made long lines push
    /// the composer row sideways instead of wrapping.
    func sizeThatFits(
        _ proposal: ProposedViewSize,
        uiView: AttachPasteTextView,
        context: Context
    ) -> CGSize? {
        guard let width = proposal.width, width > 0 else { return nil }
        return CGSize(width: width, height: Self.fittingHeight(for: uiView, width: width))
    }

    static let placeholderTag = 0x4E545811  // "NTX."

    final class Coordinator: NSObject, UITextViewDelegate {
        var parent: ComposerTextView

        init(_ parent: ComposerTextView) { self.parent = parent }

        func textViewDidChange(_ tv: UITextView) {
            parent.text = tv.text ?? ""
            syncPlaceholder(tv)
            fitHeight(tv as! AttachPasteTextView)
        }

        // No "\n" interception: the return key inserts a newline and the
        // send button sends (drafts are multiline by design).

        func textViewDidBeginEditing(_ tv: UITextView) {
            parent.onFocusChange(true)
        }

        func textViewDidEndEditing(_ tv: UITextView) {
            parent.onFocusChange(false)
        }

        func syncPlaceholder(_ tv: UITextView) {
            let label = tv.viewWithTag(ComposerTextView.placeholderTag) as? UILabel
            label?.isHidden = !tv.text.isEmpty
        }

        /// Grow with content up to the ceiling, then scroll internally —
        /// always keeping the caret visible in scroll mode.
        func fitHeight(_ tv: UITextView) {
            let fit = tv.sizeThatFits(
                CGSize(width: tv.bounds.width, height: .greatestFiniteMagnitude)
            ).height
            let target = min(
                max(fit, ComposerTextView.minHeight),
                ComposerTextView.maxLinesHeight(for: tv)
            )
            tv.isScrollEnabled = fit > target + 1
            // Once internal scrolling kicks in, keep the caret on screen:
            // without this the cursor can drift above the visible frame
            // while typing near the bottom of the scroll view.
            if tv.isScrollEnabled {
                tv.scrollRangeToVisible(tv.selectedRange)
            }
            parent.onHeightChange(target)
        }
    }
}

/// The paste-aware text view: non-text clips on the pasteboard trigger a
/// callback instead of the default insertion no-op.
final class AttachPasteTextView: UITextView {
    var onPasteAttachment: (() -> Void)?

    /// Files copied in the Files app show up as pasteboard item providers
    /// (e.g. a .mov registered under public.movie).
    private var fileProviders: [NSItemProvider] {
        UIPasteboard.general.itemProviders.filter {
            $0.hasItemConformingToTypeIdentifier(UTType.movie.identifier) ||
            $0.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier)
        }
    }

    private var clipboardHasAttachment: Bool {
        UIPasteboard.general.hasImages || !fileProviders.isEmpty
    }

    override func canPerformAction(_ action: Selector, withSender sender: Any?) -> Bool {
        if action == #selector(paste(_:)) {
            // Make Paste selectable even when the clipboard holds only a
            // media file (stock logic only checks text). `hasStrings` reads
            // pasteboard metadata only — touching `.string` here would trip
            // the system paste-permission prompt on every long-press,
            // before the user pastes anything.
            return UIPasteboard.general.hasStrings || clipboardHasAttachment
        }
        return super.canPerformAction(action, withSender: sender)
    }

    override func paste(_ sender: Any?) {
        if clipboardHasAttachment {
            onPasteAttachment?()
            return
        }
        super.paste(sender)
    }
}
