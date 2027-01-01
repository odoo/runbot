import { DataTablePlugin } from "./plugin";

const GROUP_SELECTOR = ".table-group-divider";
const GROUP_HEADER_SELECTOR = `${GROUP_SELECTOR} > tr > th, ${GROUP_SELECTOR} > .table-group-header`;
const HIDDEN_GROUP_CLASS = "table-group-hidden";
const TOGGLER_CLASS = "table-group-toggler";
const COLLAPSE_SELECTOR = "[data-toggle='table-group-collapse']";
// interactive content of a group header, keeping its own behaviour
const INTERACTIVE_SELECTOR = `a, button:not(.${TOGGLER_CLASS}), input, label, select, textarea`;

/**
 * Each `.table-group-divider` tbody collapses by clicking its header or the toggler button added to it,
 * or all of them at once with the `table-group-collapse` button.
 * Groups can be nested, as elements with a `.table-group-header`, and are then left out of the collapse button.
 * With `data-group-header-click="false"`, only the toggler button collapses a group.
 */
export class GroupPlugin extends DataTablePlugin {
    connect() {
        for (const group of this.groups) {
            this.addToggler(group);
        }
        this.dataTable.addEventListener("click", this._onClick);
        this.update();
    }

    disconnect() {
        this.dataTable.removeEventListener("click", this._onClick);
        for (const toggler of this.dataTable.querySelectorAll(`.${TOGGLER_CLASS}`)) {
            toggler.remove();
        }
    }

    get groups() {
        return [...this.dataTable.querySelectorAll(GROUP_SELECTOR)];
    }

    get topLevelGroups() {
        return this.groups.filter((group) => !group.parentElement.closest(GROUP_SELECTOR));
    }

    get isAllCollapsed() {
        return this.topLevelGroups.every((group) => group.classList.contains(HIDDEN_GROUP_CLASS));
    }

    // makes the group operable with the keyboard and exposes its state
    addToggler(group) {
        const header = group.querySelector(GROUP_HEADER_SELECTOR);
        const toggler = document.createElement("button");
        toggler.type = "button";
        toggler.className = TOGGLER_CLASS;
        toggler.setAttribute("aria-label", header.textContent.trim());
        header.prepend(toggler);
    }

    toggleAll() {
        const collapse = !this.isAllCollapsed;
        for (const group of this.topLevelGroups) {
            group.classList.toggle(HIDDEN_GROUP_CLASS, collapse);
        }
        this.update();
    }

    update() {
        for (const group of this.groups) {
            const expanded = !group.classList.contains(HIDDEN_GROUP_CLASS);
            group.querySelector(`.${TOGGLER_CLASS}`).setAttribute("aria-expanded", String(expanded));
        }
        const button = this.dataTable.querySelector(COLLAPSE_SELECTOR);
        if (button) {
            // nothing to expand or collapse
            button.classList.toggle("d-none", !this.groups.length);
            button.textContent = this.isAllCollapsed ? "Expand all" : "Collapse all";
        }
    }

    _onClick = (ev) => {
        if (ev.target.closest(COLLAPSE_SELECTOR)) {
            this.toggleAll();
            return;
        }
        const togglerOnly = this.dataTable.dataset.groupHeaderClick === "false";
        const header = ev.target.closest(togglerOnly ? `.${TOGGLER_CLASS}` : GROUP_HEADER_SELECTOR);
        if (header && !ev.target.closest(INTERACTIVE_SELECTOR)) {
            const top = header.getBoundingClientRect().top;
            header.closest(GROUP_SELECTOR).classList.toggle(HIDDEN_GROUP_CLASS);
            this.update();
            // a sticky header stays under the mouse
            window.scrollBy({ top: header.getBoundingClientRect().top - top, behavior: "instant" });
        }
    };
}
