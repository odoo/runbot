import { registry } from "@web/core/registry";

const ERROR_SELECTOR = `data-table tbody:has(code:contains("Frontend tour error"))`;

registry.category("web_tour.tours").add("runbot_frontend_error_flow", {
    steps: () => [
        {
            content: "Expand the error",
            trigger: `${ERROR_SELECTOR}.table-group-hidden .table-group-toggler`,
            run: "click",
        },
        {
            content: "Assign the error",
            trigger: `${ERROR_SELECTOR}:not(.table-group-hidden) action-button:contains("Assign to me")`,
            run: "click",
        },
        {
            content: "The assignee is updated in place, keeping the error expanded",
            trigger: `${ERROR_SELECTOR}:not(.table-group-hidden):not(:has(action-button))`,
        },
    ],
});
