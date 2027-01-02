import type { Metadata } from "next";
import { Suspense } from "react";
import { ResetPassword } from "@/components/password-reset";

export const metadata: Metadata = { title: "New password · Threadline" };

export default function Page() {
  return (
    <Suspense>
      <ResetPassword />
    </Suspense>
  );
}
