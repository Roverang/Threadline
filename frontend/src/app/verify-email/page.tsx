import type { Metadata } from "next";
import { Suspense } from "react";
import { VerifyEmail } from "@/components/verify-email";

export const metadata: Metadata = { title: "Confirm email · Threadline" };

export default function Page() {
  return (
    <Suspense>
      <VerifyEmail />
    </Suspense>
  );
}
