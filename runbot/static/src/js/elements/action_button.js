import { BaseButton } from "./base_button";

const CSRF_TOKEN_SELECTOR = "meta[name='csrf-token']";

/**
 * Posts to `data-url` along with the current `location`, then follows the url returned by the controller if
 * any, or reloads the current page.
 */
class ActionButton extends BaseButton {
    connectedCallback() {
        super.connectedCallback();
        this.addEventListener("click", this._onAction);
    }

    disconnectedCallback() {
        super.disconnectedCallback();
        this.removeEventListener("click", this._onAction);
    }

    async _onAction() {
        this.setAttribute("disabled", "");
        try {
            const response = await fetch(this.dataset.url, {
                method: "POST",
                body: new URLSearchParams({
                    csrf_token: document.querySelector(CSRF_TOKEN_SELECTOR).content,
                    location: window.location.href,
                }),
            });
            // expired session redirecting to the login page, or csrf token of a previous session (400)
            if (response.redirected || response.status === 400) {
                window.location.reload();
                return;
            }
            if (!response.ok) {
                throw new Error(`${response.status} ${response.statusText}`);
            }
            const url = (await response.text()).trim();
            if (url) {
                // enabled again if the page is restored from the back/forward cache
                window.addEventListener("pageshow", () => this.removeAttribute("disabled"), { once: true });
                window.location.assign(url);
            } else {
                window.location.reload();
            }
        } catch (error) {
            console.error(error);
            this.removeAttribute("disabled");
        }
    }
}

customElements.define("action-button", ActionButton);
