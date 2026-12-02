import { paths, type ApplicationStatus, type DecisionView } from "@crs/api";
import { ApiError, api, requireSession } from "@crs/auth/server";
import { Card, ReasonList, StatusBadge, Timeline, formatDateTimeVi, formatVnd, shortRef, type TimelineItem } from "@crs/ui";
import { notFound } from "next/navigation";
import { PayslipUpload } from "./PayslipUpload";

export const dynamic = "force-dynamic";

const HEADLINE: Record<ApplicationStatus, { title: string; text: string; icon: string }> = {
  submitted: {
    title: "Hồ sơ đang được đánh giá",
    text: "Hệ thống đang đánh giá hồ sơ. Trang sẽ có kết quả sau ít phút; bạn có thể tải lại trang.",
    icon: "…",
  },
  manual_review: {
    title: "Hồ sơ cần thẩm định thêm",
    text: "Một chuyên viên sẽ xem hồ sơ của bạn. Bạn không cần nộp lại hồ sơ; tải lên sao kê lương sẽ giúp duyệt nhanh hơn.",
    icon: "!",
  },
  approved: {
    title: "Hồ sơ đã được duyệt",
    text: "Chi nhánh sẽ liên hệ để ký hợp đồng. Vui lòng mang theo CCCD bản gốc.",
    icon: "✓",
  },
  rejected: {
    title: "Hồ sơ chưa được duyệt",
    text: "Dưới đây là các yếu tố ảnh hưởng nhiều nhất đến kết quả hồ sơ.",
    icon: "×",
  },
};

const STEP_LABEL: Record<ApplicationStatus, string> = {
  submitted: "Đã nhận hồ sơ",
  manual_review: "Chuyên viên thẩm định",
  approved: "Đã duyệt",
  rejected: "Chưa được duyệt",
};

function timeline(decision: DecisionView): TimelineItem[] {
  const items: TimelineItem[] = decision.history.map((h, i) => ({
    label: i > 0 && h.status === "manual_review" ? "Đã đánh giá tự động · cần thẩm định" : STEP_LABEL[h.status],
    at: h.at,
    state: "done",
  }));
  if (decision.status === "submitted") items.push({ label: "Đánh giá tự động", state: "current" });
  if (decision.status === "manual_review") items.push({ label: "Chuyên viên thẩm định", state: "current" });
  if (decision.status === "submitted" || decision.status === "manual_review") items.push({ label: "Kết quả", state: "todo" });
  return items;
}

export default async function ApplicationStatusPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const session = await requireSession("customers", ["applicant"]);
  let decision: DecisionView;
  try {
    decision = await api<DecisionView>("customers", session, paths.decision(id));
  } catch (error) {
    // Another applicant's file looks the same as a missing one (E12 AC4); the API audits the denial.
    if (error instanceof ApiError && (error.status === 403 || error.status === 404)) notFound();
    throw error;
  }
  const head = HEADLINE[decision.status];

  return (
    <div className="stack">
      <div className="stack" style={{ gap: 4 }}>
        <div className="row">
          <h1 style={{ margin: 0 }}>Hồ sơ {shortRef(decision.application_id)}</h1>
          <StatusBadge status={decision.status} locale="vi" />
        </div>
        <p className="muted" style={{ margin: 0 }}>
          <span className="amount">{formatVnd(decision.amt_credit)}</span> · nộp {formatDateTimeVi(decision.submitted_at)}
        </p>
      </div>

      <div className="layout-2col">
        <div className="stack">
          <Card>
            <div className="status-head">
              <span className={`status-icon ${decision.status}`} aria-hidden="true">{head.icon}</span>
              <div className="stack" style={{ gap: 4 }}>
                <h2 style={{ margin: 0, fontSize: 20 }}>{head.title}</h2>
                <p style={{ margin: 0 }}>{head.text}</p>
              </div>
            </div>
          </Card>
          {decision.reasons.length > 0 && decision.status === "rejected" ? (
            <Card title="Những yếu tố ảnh hưởng nhiều nhất">
              <p className="muted" style={{ margin: 0, fontSize: 14 }}>
                Tối đa bốn yếu tố làm tăng rủi ro trong đánh giá hồ sơ của bạn, xếp từ ảnh hưởng nhiều đến ít.
              </p>
              <ReasonList reasons={decision.reasons} />
              <p className="muted" style={{ margin: 0, fontSize: 13 }}>
                Các yếu tố mô tả cách mô hình đánh giá hồ sơ, không phải nhận xét về cá nhân bạn. Hồ sơ không bao giờ bị
                từ chối chỉ vì hệ thống gặp sự cố.
              </p>
            </Card>
          ) : null}
          {decision.reasons.length > 0 && decision.status === "manual_review" ? (
            <Card title="Vì sao hồ sơ cần chuyên viên xem xét">
              <ReasonList reasons={decision.reasons} />
              <p className="muted" style={{ margin: 0, fontSize: 13 }}>
                Đây chưa phải là kết quả từ chối. Chuyên viên sẽ quyết định sau khi xem hồ sơ.
              </p>
            </Card>
          ) : null}
          <Card title="Bạn có thể làm gì">
            {decision.status === "manual_review" ? <PayslipUpload applicationId={decision.application_id} /> : null}
            {decision.status === "rejected" ? (
              <p style={{ margin: 0 }}>
                Nếu bạn cho rằng kết quả chưa đúng hoặc có thông tin mới, hãy liên hệ đơn vị đã tiếp nhận hồ sơ và đề nghị
                xem xét lại, kèm mã hồ sơ <strong>{shortRef(decision.application_id)}</strong>. Một chuyên viên sẽ xem xét
                đề nghị của bạn.
              </p>
            ) : null}
            <details>
              <summary>Giải đáp về kết quả hồ sơ</summary>
              <p>Hãy lưu mã <strong>{shortRef(decision.application_id)}</strong> để cung cấp cho đơn vị đã tiếp nhận hồ sơ khi trao đổi về kết quả hoặc thủ tục khiếu nại.</p>
            </details>
          </Card>
        </div>
        <aside>
          <Card title="Tiến trình">
            <Timeline items={timeline(decision)} />
          </Card>
        </aside>
      </div>
    </div>
  );
}
