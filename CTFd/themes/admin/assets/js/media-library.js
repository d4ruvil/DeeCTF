import $ from "jquery";
import Vue from "vue";
import MediaLibrary from "./components/files/MediaLibrary.vue";

export function showMediaLibrary(editor) {
  const mediaModal = Vue.extend(MediaLibrary);

  // Create an empty div and append it to our <main>
  let vueContainer = document.createElement("div");
  document.querySelector("main").appendChild(vueContainer);

  // Create MediaLibrary component and pass it our editor
  let m = new mediaModal({
    propsData: {
      editor: editor,
    },
    // Mount to the empty div
  }).$mount(vueContainer);

  // Destroy the Vue instance and the media modal when closed
  $("#media-modal").on("hidden.bs.modal", function (_e) {
    m.$destroy();
    $("#media-modal").remove();
  });

  // Pop the Component modal
  $("#media-modal").modal();
}
