import { gettext } from "./i18n";
import { Tooltip } from "bootstrap";

export function copyToClipboard($input) {
  const tooltip = new Tooltip($input, {
    title: gettext("Copied!"),
    trigger: "manual",
  });

  navigator.clipboard.writeText($input.value).then(() => {
    tooltip.show();
    setTimeout(() => {
      tooltip.hide();
    }, 1500);
  });
}
