import $ from "jquery";
import EasyMDE from "easymde";
import { showMediaLibrary } from "./media-library";
import { loadHighlighter } from "./highlight";

export function bindMarkdownEditor(elem) {
  if (Object.hasOwn(elem, "mde") === false) {
    let mde = new EasyMDE({
      autoDownloadFontAwesome: false,
      toolbar: [
        "bold",
        "italic",
        "heading",
        "|",
        "quote",
        "unordered-list",
        "ordered-list",
        "|",
        "link",
        "image",
        {
          name: "media",
          action: (editor) => {
            showMediaLibrary(editor);
          },
          className: "fas fa-file-upload",
          title: "Media Library",
        },
        "|",
        "preview",
        "guide",
      ],
      element: elem,
      initialValue: $(elem).val(),
      forceSync: true,
      minHeight: "200px",
      renderingConfig: {
        codeSyntaxHighlighting: true,
      },
      // EasyMDE accepts null while an asynchronous preview is being rendered.
      previewRender(text, preview) {
        if (this.renderingConfig.hljs) return this.parent.markdown(text);
        loadHighlighter().then((hljs) => {
          this.renderingConfig.hljs = hljs;
          preview.innerHTML = this.parent.markdown(this.parent.value());
        });
        return null;
      },
    });
    elem.mde = mde;
    elem.codemirror = mde.codemirror;
    $(elem).on("change keyup paste", function () {
      mde.codemirror.getDoc().setValue($(elem).val());
      mde.codemirror.refresh();
    });
  }
}

export function bindMarkdownEditors() {
  $("textarea.markdown").each(function (_i, e) {
    bindMarkdownEditor(e);
  });
}
