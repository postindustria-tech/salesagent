/**
 * Copy text from an admin page, with fallbacks for a browser that refuses.
 *
 * A browser may reject the Clipboard API: a permissions policy, a denied permission, or a
 * page that is not a secure context (then the API is missing). A copy button that only makes
 * that call leaves the operator with an error and no text.
 *
 * Order of attempts:
 *   1. the Clipboard API;
 *   2. the selection-based copy (document.execCommand), which that policy does not cover;
 *   3. a panel that shows the text, selected, to copy by hand. It keeps line breaks, which a
 *      prompt() field would not.
 *
 * Resolves to true when the text is on the clipboard, and to false when it was only shown.
 * It never rejects, so a caller needs no .catch: show "Copied" feedback only on true.
 *
 * @param {string} text  what to copy
 * @param {string} [label]  what the text is, for the panel of the last attempt
 * @returns {Promise<boolean>}
 */
function copyTextWithFallback(text, label) {
    function copyBySelection() {
        const previousFocus = document.activeElement;
        const field = document.createElement('textarea');
        let copied = false;
        try {
            field.value = text;
            field.setAttribute('readonly', '');
            field.style.position = 'fixed';
            field.style.top = '0';
            field.style.left = '-9999px';
            document.body.appendChild(field);
            field.select();
            copied = document.execCommand('copy');
        } catch (error) {
            copied = false;
        } finally {
            field.remove();
            if (previousFocus && typeof previousFocus.focus === 'function') {
                previousFocus.focus();
            }
        }
        return copied;
    }

    function showForManualCopy() {
        const previousFocus = document.activeElement;
        const overlay = document.createElement('div');
        overlay.setAttribute('role', 'dialog');
        overlay.setAttribute('aria-modal', 'true');
        overlay.style.cssText =
            'position:fixed;inset:0;z-index:2000;background:rgba(0,0,0,0.5);' +
            'display:flex;align-items:center;justify-content:center;';

        const panel = document.createElement('div');
        panel.style.cssText =
            'background:#fff;color:#212529;padding:16px;border-radius:6px;' +
            'width:min(640px,90vw);box-shadow:0 4px 24px rgba(0,0,0,0.3);';

        const message = document.createElement('p');
        message.textContent =
            (label || 'This text') +
            ' could not be copied automatically. It is selected below: press Ctrl+C (Cmd+C on a Mac).';

        const field = document.createElement('textarea');
        field.value = text;
        field.setAttribute('readonly', '');
        field.rows = Math.min(16, Math.max(2, text.split('\n').length));
        field.style.cssText = 'width:100%;font-family:monospace;font-size:13px;margin-bottom:12px;';

        const closeButton = document.createElement('button');
        closeButton.type = 'button';
        closeButton.className = 'btn btn-secondary';
        closeButton.textContent = 'Close';

        function close() {
            overlay.remove();
            if (previousFocus && typeof previousFocus.focus === 'function') {
                previousFocus.focus();
            }
        }
        closeButton.addEventListener('click', close);
        overlay.addEventListener('keydown', function (keyEvent) {
            if (keyEvent.key === 'Escape') {
                close();
            }
        });

        panel.appendChild(message);
        panel.appendChild(field);
        panel.appendChild(closeButton);
        overlay.appendChild(panel);
        // An open modal <dialog> makes the rest of the page inert, so the panel goes inside it.
        (document.querySelector('dialog[open]') || document.body).appendChild(overlay);
        field.focus();
        field.select();
    }

    let attempt;
    try {
        attempt = navigator.clipboard.writeText(text);
    } catch (error) {
        // No Clipboard API on this page (insecure context or an old browser).
        attempt = Promise.reject(error);
    }

    return attempt.then(() => true).catch(() => {
        if (copyBySelection()) {
            return true;
        }
        try {
            showForManualCopy();
        } catch (error) {
            // Nothing left to try; the caller shows no "Copied" feedback.
        }
        return false;
    });
}
