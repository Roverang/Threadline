import type { Metadata } from "next";
import { Suspense } from "react";
import { ForgotPassword } from "@/components/password-reset";

export const metadata: Metadata = { title: "Reset password · Threadline" };

export default function Page() {
  return (
    <Suspense>
      <ForgotPassword />
    </Suspense>
  );
}
