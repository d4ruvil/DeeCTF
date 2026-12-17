import { gettext } from "../utils/i18n";
export default () => {
  // Give the existing blank choices readable labels without changing their values.
  for (const [field, label] of [
    ["language", gettext("Default language")],
    ["country", gettext("Not specified")],
  ]) {
    const option = document.querySelector(
      `.dee-settings select[name="${field}"] option[value=""]`,
    );
    if (option && !option.textContent.trim()) option.textContent = label;
  }

  document.querySelectorAll(".form-control").forEach($el => {
    $el.addEventListener("onfocus", () => {
      $el.classList.remove("input-filled-invalid");
      $el.classList.add("input-filled-valid");
    });

    $el.addEventListener("onblur", () => {
      if ($el.nodeValue === "") {
        $el.classList.remove("input-filled-valid");
        $el.classList.remove("input-filled-invalid");
      }
    });

    if ($el.nodeValue) {
      $el.classList.add("input-filled-valid");
    }
  });

  document.querySelectorAll(".page-select").forEach($el => {
    $el.addEventListener("change", e => {
      const url = new URL(window.location);
      url.searchParams.set("page", e.target.value ?? "1");
      window.location.href = url.toString();
    });
  });
};
