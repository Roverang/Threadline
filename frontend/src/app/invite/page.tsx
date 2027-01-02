import type { Metadata } from "next";
import { Suspense } from "react";
import { Invitation } from "@/components/invitation";

export const metadata: Metadata = { title: "Invitation · Threadline" };

export default function Page() {
  return (
    <Suspense>
      <Invitation />
    </Suspense>
  );
}
