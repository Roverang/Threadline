import type { Metadata } from "next";
import { Suspense } from "react";
import { WorkspaceDocuments } from "@/components/workspace-documents";

export const metadata: Metadata = { title: "Documents · Threadline" };

export default function WorkspacePage() {
  return (
    <Suspense>
      <WorkspaceDocuments />
    </Suspense>
  );
}
