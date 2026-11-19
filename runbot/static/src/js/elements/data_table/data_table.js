import { FilterPlugin } from "./filter_plugin";
import { GroupPlugin } from "./group_plugin";

/**
 * Wraps a table, enabling the plugins set on it, e.g. `<data-table data-group="true">`.
 */
export class DataTable extends HTMLElement {
    // by name of the `data-<name>` attribute enabling them when set to "true"
    static plugins = { filter: FilterPlugin, group: GroupPlugin };

    connectedCallback() {
        this.activePlugins = [];
        for (const [name, Plugin] of Object.entries(this.constructor.plugins)) {
            if (this.dataset[name] === "true") {
                const plugin = new Plugin(this);
                plugin.connect();
                this.activePlugins.push(plugin);
            }
        }
    }

    disconnectedCallback() {
        for (const plugin of this.activePlugins) {
            plugin.disconnect();
        }
        this.activePlugins = [];
    }

    // body rows, without the header ones
    get rows() {
        return [...this.querySelectorAll("tbody > tr:not(:has(th))")];
    }
}

customElements.define("data-table", DataTable);
