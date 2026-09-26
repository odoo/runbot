import { browser } from "@web/core/browser/browser";
import { registry } from "@web/core/registry";

registry.category("web_tour.tours").add("runbot_frontend_main_flow", {
    steps: () => [
        {
            content: "Open the frontend tour project from the main Runbot page",
            trigger: `#top_menu .nav-link:contains("Runbot UI Tour Project")`,
            run: "click",
            expectUnloadPage: true,
        },
        {
            content: "The project frontend is selected",
            trigger: `.active_project:contains("Runbot UI Tour Project")`,
        },
        {
            content: "Search for the frontend tour bundle",
            trigger: `form[role="search"] input[name="search"]`,
            run: "edit ui-tour-active",
        },
        {
            content: "Submit the bundle search",
            trigger: `form[role="search"] button[type="submit"]`,
            run: "click",
            expectUnloadPage: true,
        },
        {
            content: "The bundles page renders the fixture batch",
            trigger: `.bundle_row:has(a[title="View Bundle ui-tour-active"]) .slot_name:contains("Frontend tour trigger")`,
        },
        {
            content: "Copy the bundle name",
            trigger: `.bundle_row:has(a[title="View Bundle ui-tour-active"]) copy-button[data-copy-text="ui-tour-active"]`,
            async run() {
                const expected = "ui-tour-active";
                const origWriteText = browser.navigator.clipboard.writeText;
                browser.navigator.clipboard.writeText = (text) => {
                    let success = false;
                    if (text === expected) {
                        success = true;
                    }
                    browser.navigator.clipboard.writeText = origWriteText;
                    if (!success) {
                        throw new Error(`Clipboard mock received "${text}" but expected "${expected}"`);
                    }
                }
                await this.anchor.click();
            },
        },
        {
            content: "Open the accessible lazy build options",
            trigger: `.bundle_row:has(a[title="View Bundle ui-tour-active"]) build-options-dropdown[role="button"][tabindex="0"]`,
            run: "click",
        },
        {
            content: "The build options are rendered lazily",
            trigger: `.bundle_row:has(a[title="View Bundle ui-tour-active"]) build-options-dropdown + .dropdown-menu .dropdown-item:contains("Rebuild"):not(:visible)`,
        },
        {
            content: "Open the bundle from the bundles page",
            trigger: `a[title="View Bundle ui-tour-active"]`,
            run: "click",
            expectUnloadPage: true,
        },
        {
            content: "The bundle page renders its batch",
            trigger: `.batch_row .slot_name:contains("Frontend tour trigger")`,
        },
        {
            content: "Disable all the triggers of the bundle",
            trigger: `[aria-label="Triggers configuration"] action-button:contains("Disable all")`,
            run: "click",
            expectUnloadPage: true,
        },
        {
            content: "The page is reloaded with the disabled preset active",
            trigger: `[aria-label="Triggers configuration"] action-button.active[aria-pressed="true"]:contains("Disable all")`,
        },
        {
            content: "Show the custom triggers",
            trigger: `[aria-label="Triggers configuration"] expander-button[aria-expanded="false"]:contains("Custom")`,
            run: "click",
        },
        {
            content: "The custom triggers are shown and kept in the url",
            trigger: `#customTriggers:visible:contains("Frontend tour trigger")`,
            run() {
                if (new URL(browser.location.href).searchParams.get("expand_custom") !== "1") {
                    throw new Error(`Expected expand_custom=1 in ${browser.location.href}`);
                }
            },
        },
        {
            content: "Reset the triggers to their default",
            trigger: `[aria-label="Triggers configuration"] action-button:contains("Default")`,
            run: "click",
            expectUnloadPage: true,
        },
        {
            content: "The page is reloaded with the default preset active",
            trigger: `[aria-label="Triggers configuration"] action-button.active[aria-pressed="true"]:contains("Default")`,
        },
        {
            content: "The custom triggers are still shown after the reload",
            trigger: `[aria-label="Triggers configuration"] expander-button[aria-expanded="true"]:contains("Custom")`,
        },
        {
            content: "Open the batch from the bundle page",
            trigger: `.batch_row .batch_tile > .card > a`,
            run: "click",
            expectUnloadPage: true,
        },
        {
            content: "The batch page renders the bundle and build",
            trigger: `.batch_builds .slot_name:contains("Frontend tour trigger")`,
        },
        {
            content: "Open the build from the batch page",
            trigger: `.batch_builds .slot_name:contains("Frontend tour trigger")`,
            run: "click",
            expectUnloadPage: true,
        },
        {
            content: "The build page preserves the bundle, batch, and build context",
            trigger: `.breadcrumb:has(a:contains("ui-tour-active")):has(a:contains("Frontend tour trigger")):has(a:contains("Frontend UI tour build"))`,
        },
        {
            content: "The successful children are shown by default",
            trigger: `.build_child:contains("Frontend UI tour child ok"):visible`,
        },
        {
            content: "Hide successful build rows",
            trigger: `expander-button[aria-expanded="true"] .fa-compress`,
            run: "click",
        },
        {
            content: "The successful build rows expander is collapsed",
            trigger: `expander-button[aria-expanded="false"] .fa-expand`,
        },
        {
            content: "Only the successful children are hidden",
            trigger: `.build_children:has(.build_child:contains("Frontend UI tour child ok"):not(:visible)):has(.build_child:contains("Frontend UI tour child ko"):visible)`,
        },
        {
            content: "Open the build options",
            trigger: `build-options-dropdown[data-description="Frontend UI tour build"]`,
            run: "click",
        },
        {
            content: "Rebuild the build",
            trigger: `build-options-dropdown[data-description="Frontend UI tour build"] + .dropdown-menu action-button:contains("Rebuild"):not(:visible)`,
            run: "click",
            expectUnloadPage: true,
        },
        {
            content: "The new build is opened within its batch",
            trigger: `build-options-dropdown[data-description="Frontend UI tour build"][data-global_state="pending"]`,
            run() {
                if (!/^\/runbot\/batch\/\d+\/build\/\d+$/.test(browser.location.pathname)) {
                    throw new Error(`Expected a build url within its batch, got ${browser.location.pathname}`);
                }
            },
        },
    ],
});
