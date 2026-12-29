/** Save *content* on the person's device as *name*. */
export function downloadFile(name: string, content: Blob): void {
  const url = URL.createObjectURL(content);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  // Following the link resolves the blob URL at once, so the download keeps
  // the file after the URL is revoked.
  URL.revokeObjectURL(url);
}
