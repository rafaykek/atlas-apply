import { ArrowLeft } from "lucide-react";
import { Link, useParams } from "react-router";
import { EmptyState } from "@/components/ui";
import { JobDetailView } from "./JobDetail";

export default function JobDetailPage() {
  const { id } = useParams();
  const jobId = Number(id);
  return (
    <div className="mx-auto max-w-[920px] pb-12">
      <div className="px-5 pt-4">
        <Link to="/jobs" className="inline-flex items-center gap-1 text-xs text-fg-3 hover:text-fg">
          <ArrowLeft className="size-3.5" /> All jobs
        </Link>
      </div>
      {Number.isFinite(jobId) && jobId > 0 ? (
        <div className="mt-2 rounded-lg border-line sm:mx-5 sm:mt-3 sm:border sm:bg-surface">
          <JobDetailView id={jobId} />
        </div>
      ) : (
        <EmptyState title="Invalid job link" />
      )}
    </div>
  );
}
