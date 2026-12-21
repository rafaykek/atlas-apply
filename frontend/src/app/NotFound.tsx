import { Compass } from "lucide-react";
import { Link } from "react-router";
import { EmptyState, buttonClass } from "@/components/ui";

export function NotFoundPage() {
  return (
    <EmptyState
      className="mt-16"
      icon={<Compass />}
      title="Page not found"
      description="This page doesn't exist. It may have moved, or the link is out of date."
      action={
        <Link to="/" className={buttonClass({ size: "sm" })}>
          Back to overview
        </Link>
      }
    />
  );
}
