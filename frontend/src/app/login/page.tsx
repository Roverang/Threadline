import type { Metadata } from "next";
import { Suspense } from "react";
import { AuthForm } from "@/components/auth-form";
import { SignedOut } from "@/components/session-gate";

export const metadata: Metadata = { title: "Sign in · Threadline" };

export default function LoginPage() {
  return (
    <Suspense>
      <SignedOut>
        <AuthForm mode="login" />
      </SignedOut>
    </Suspense>
  );
}
