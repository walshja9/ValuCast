(() => {
  const button = document.querySelector(".share-copy");
  const download = document.querySelector("a[download]");
  const status = document.querySelector(".share-copy-status");
  if (!button || !download || !status || !window.ClipboardItem || !navigator.clipboard?.write) return;
  if (ClipboardItem.supports && !ClipboardItem.supports("image/png")) return;

  async function readImage() {
    const response = await fetch(download.href);
    if (!response.ok) throw new Error("PNG unavailable");
    const image = await response.blob();
    if (image.type !== "image/png") throw new Error("Expected a PNG");
    return image;
  }

  button.hidden = false;
  button.addEventListener("click", async () => {
    button.disabled = true;
    status.textContent = "Copying image…";
    try {
      // Give the clipboard the promise during the click, before fetching the bytes.
      await navigator.clipboard.write([new ClipboardItem({ "image/png": readImage() })]);
      status.textContent = "Image copied.";
    } catch {
      status.textContent = "Couldn’t copy the image. Use Download PNG.";
    } finally {
      button.disabled = false;
    }
  });
})();
