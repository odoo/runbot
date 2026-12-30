import { BaseButton } from "./base_button";

class CopyButton extends BaseButton {
    onClick() {
        if (!navigator.clipboard) {
            // eslint-disable-next-line no-console
            console.error("Clipboard not supported");
            return;
        }
        navigator.clipboard.writeText(this.dataset.copyText);
    }
}

customElements.define("copy-button", CopyButton);
