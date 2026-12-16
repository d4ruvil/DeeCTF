export async function loadHighlighter() {
  try {
    return (await import("highlight.js")).default;
  } catch (error) {
    // An unavailable chunk should still leave readable code and previews.
    console.warn("Could not load syntax highlighting", error);
    return null;
  }
}

export async function highlightCode(root) {
  const blocks = root.querySelectorAll("pre code");
  if (!blocks.length) return;

  const hljs = await loadHighlighter();
  if (hljs) blocks.forEach((block) => hljs.highlightElement(block));
}
