import { useEffect, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { TextField, textField } from "@web/views/fields/text/text_field";

const NEAR_LIMIT_RATIO = 0.8;

/**
 * Text field showing how much of a soft character limit is used while typing.
 * The limit is not enforced, it tells the user when the text will be cut elsewhere
 * (e.g. on a card preview). Whitespace is collapsed before counting, like the server does.
 * Option `limit_field`: name of the integer field of the record holding the limit.
 */
export class CharCounterField extends TextField {
    static template = "runbot.CharCounterField";
    static props = {
        ...TextField.props,
        limitField: { type: String },
    };

    setup() {
        super.setup();
        this.state = useState({ length: this.countChars(this.props.record.data[this.props.name]) });
        useEffect(
            (textarea) => {
                if (!textarea) {
                    return;
                }
                const onInput = () => {
                    this.state.length = this.countChars(textarea.value);
                };
                textarea.addEventListener("input", onInput);
                return () => textarea.removeEventListener("input", onInput);
            },
            () => [this.textareaRef.el]
        );
    }

    countChars(text) {
        return (text || "").trim().replace(/\s+/g, " ").length;
    }

    get limit() {
        return this.props.record.data[this.props.limitField];
    }

    get isOver() {
        return this.state.length > this.limit;
    }

    get isNear() {
        return this.state.length >= this.limit * NEAR_LIMIT_RATIO;
    }

    get percent() {
        return Math.min(100, Math.round((this.state.length / this.limit) * 100));
    }
}

export const charCounterField = {
    ...textField,
    component: CharCounterField,
    extractProps: (fieldInfo, dynamicInfo) => ({
        ...textField.extractProps(fieldInfo, dynamicInfo),
        limitField: fieldInfo.options.limit_field,
    }),
};

registry.category("fields").add("runbot_char_counter", charCounterField);
