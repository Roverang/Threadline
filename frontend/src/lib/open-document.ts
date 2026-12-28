import { apiBlob } from "@/lib/session";

/**
 * Show an original document, at a page if it has pages.
 *
 * The file needs the access token, so it is fetched and shown from memory. Must be called
 * directly from a click: browsers block tabs that are opened later.
 */
export async function openDocument(
  workspacePath: string,
  { document_id, filename, page }: { document_id: string; filename: string; page: number | null },
): Promise<void> {
  const inline = !filename.toLowerCase().endsWith(".docx"); // browsers cannot display these
  const tab = inline ? window.open("", "_blank") : null;
  try {
    const url = URL.createObjectURL(
      await apiBlob(`${workspacePath}/documents/${document_id}/file`),
    );
    if (tab) {
      tab.opener = null;
      tab.location.href = page === null ? url : `${url}#page=${page}`;
    } else {
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      link.click();
    }
    setTimeout(() => URL.revokeObjectURL(url), 60_000);
  } catch (cause) {
    tab?.close();
    throw cause;
  }
}
