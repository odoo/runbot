import { BaseButton } from "./base_button";

const CSRF_TOKEN_SELECTOR = "meta[name='csrf-token']";

/**
 * Posts to `data-url` along with the current `location`. The controller is expected to redirect, either:
 * - to another page, which is then opened
 * - back to `location`, whose response is used to update the closest `data-action-region` around the button,
 *   leaving the rest of the page untouched. Without such region, the page is reloaded.
 *
 * The name of a region identifies it in the updated page, all the regions sharing it are updated.
 *
 * @example
 *   <td data-action-region="error-12-responsible">
 *       <action-button data-url="/runbot/error/12/assign">Assign to me</action-button>
 *   </td>
 */
class ActionButton extends BaseButton {
    async onClick() {
        this.setAttribute("disabled", "");
        try {
            const response = await fetch(this.dataset.url, {
                method: "POST",
                body: new URLSearchParams({
                    csrf_token: document.querySelector(CSRF_TOKEN_SELECTOR).content,
                    location: window.location.href,
                }),
            });
            const url = new URL(response.url);
            // expired session, or csrf token of a previous session (400)
            if (url.pathname === "/web/login" || response.status === 400) {
                window.location.reload();
                return;
            }
            if (!response.ok) {
                throw new Error(`${response.status} ${response.statusText}`);
            }
            if (url.pathname + url.search !== window.location.pathname + window.location.search) {
                // enabled again if the page is restored from the back/forward cache
                window.addEventListener("pageshow", () => this.removeAttribute("disabled"), { once: true });
                window.location.assign(url);
                return;
            }
            if (!this.updateRegion(await response.text())) {
                window.location.reload();
            }
        } catch (error) {
            console.error(error);
            this.removeAttribute("disabled");
        }
    }

    // returns whether there was a region to update
    updateRegion(html) {
        const name = this.closest("[data-action-region]")?.dataset.actionRegion;
        const selector = `[data-action-region="${CSS.escape(name)}"]`;
        const updatedRegion = new DOMParser().parseFromString(html, "text/html").querySelector(selector);
        if (!updatedRegion) {
            return false;
        }
        // the same record may be displayed several times
        for (const region of document.querySelectorAll(selector)) {
            region.replaceWith(document.importNode(updatedRegion, true));
        }
        return true;
    }
}

customElements.define("action-button", ActionButton);
