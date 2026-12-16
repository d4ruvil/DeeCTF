import "bootstrap/dist/js/bootstrap.bundle";
import $ from "jquery";
import { highlightCode } from "./highlight";
import dayjs from "dayjs";
import advancedFormat from "dayjs/plugin/advancedFormat";

dayjs.extend(advancedFormat);

export function makeSortableTables() {
  $("th.sort-col").append(` <i class="fas fa-sort"></i>`);
  $("th.sort-col").click(function () {
    var table = $(this).parents("table").eq(0);
    var rows = table
      .find("tr:gt(0)")
      .toArray()
      .sort(comparer($(this).index()));
    this.asc = !this.asc;
    if (!this.asc) {
      rows = rows.reverse();
    }
    for (var i = 0; i < rows.length; i++) {
      table.append(rows[i]);
    }
  });
  function comparer(index) {
    return function (a, b) {
      var valA = getCellValue(a, index),
        valB = getCellValue(b, index);
      return $.isNumeric(valA) && $.isNumeric(valB)
        ? valA - valB
        : valA.toString().localeCompare(valB);
    };
  }
  function getCellValue(row, index) {
    return $(row).children("td").eq(index).text();
  }
}

export function renderScheduleTooltips() {
  $("[data-schedule-time]").each((i, elem) => {
    const $elem = $(elem);
    const time = dayjs($elem.data("schedule-time")).format(
      "MMMM Do, h:mm:ss A",
    );
    $elem.attr("title", $elem.attr("title").replace("{time}", time));
  });
}

export default () => {
  // TODO: This is kind of a hack to mimic a React-like state construct.
  // It should be removed once we have a real front-end framework in place.
  $(":input").each(function () {
    $(this).data("initial", $(this).val());
  });

  $(function () {
    $("tr[data-href], td[data-href]").click(function () {
      var sel = getSelection().toString();
      if (!sel) {
        var href = $(this).attr("data-href");
        if (href) {
          window.location = href;
        }
      }
      return false;
    });

    $("[data-checkbox]").click(function (e) {
      if ($(e.target).is("input[type=checkbox]")) {
        e.stopImmediatePropagation();
        return;
      }
      let checkbox = $(this).find("input[type=checkbox]");
      // Doing it this way with an event allows data-checkbox-all to work
      checkbox.click();
      e.stopImmediatePropagation();
    });

    $("[data-checkbox-all]").on("click change", function (e) {
      const checked = $(this).prop("checked");
      const idx = $(this).index() + 1;
      $(this)
        .closest("table")
        .find(`tr td:nth-child(${idx}) input[type=checkbox]`)
        .prop("checked", checked);
      e.stopImmediatePropagation();
    });

    $("tr[data-href] a, tr[data-href] button").click(function (e) {
      // TODO: This is a hack to allow modal close buttons to work
      if (!$(this).attr("data-dismiss")) {
        e.stopPropagation();
      }
    });

    $(".page-select").change(function () {
      let url = new URL(window.location);
      url.searchParams.set("page", this.value);
      window.location.href = url.toString();
    });

    $('a[data-toggle="tab"]').on("shown.bs.tab", function (e) {
      sessionStorage.setItem("activeTab", $(e.target).attr("href"));
    });

    let activeTab = sessionStorage.getItem("activeTab");
    if (activeTab) {
      let target = $(
        `.nav-tabs a[href="${activeTab}"], .nav-pills a[href="${activeTab}"]`,
      );
      if (target.length) {
        target.tab("show");
      } else {
        sessionStorage.removeItem("activeTab");
      }
    }

    // Keep automatic binding for plugin templates. The legal fields are hidden
    // until their tab opens, unless the saved tab was restored above.
    const fields = $("textarea.markdown").filter((_i, field) => !field.mde);
    if (fields.length) {
      const initEditors = () =>
        import("./markdown-editor").then(({ bindMarkdownEditors }) => {
          bindMarkdownEditors();
        });
      if (
        fields.not("#legal textarea").length ||
        $("#legal").hasClass("active")
      ) {
        initEditors();
      } else {
        $("a[href='#legal']").one("shown.bs.tab", initEditors);
      }
    }
    makeSortableTables();
    renderScheduleTooltips();
    $('[data-toggle="tooltip"]').tooltip();

    highlightCode(document);
  });
};
