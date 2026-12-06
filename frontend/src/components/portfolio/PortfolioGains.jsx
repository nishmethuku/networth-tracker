import { useQuery, keepPreviousData } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import Card from "../Card";
import InfoTip from "../InfoTip";
import { fetchDashboard } from "../../api";
import { formatCurrencyCompact } from "../../utils/formatters";
import { groupBuyValueAndGain } from "../../utils/holdingReturns";

/** Unrealized and realized gains, shown at the top of the Portfolio page in the page's display currency. */
export default function PortfolioGains({ currency, householdId, holdings }) {
  const { t } = useTranslation();
  const { data: dashboard } = useQuery({
    queryKey: ["dashboard", currency, householdId],
    queryFn: () => fetchDashboard({ currency, householdId }),
    staleTime: 1000 * 30,
    placeholderData: keepPreviousData,
  });
  const buy = groupBuyValueAndGain(holdings || []);
  if (!dashboard) return null;
  return (
    <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: "1.5rem", marginBottom: "1.5rem" }}>
      {buy.buyValue != null && (
        <Card
          title="Total Buy Value"
          value={formatCurrencyCompact(buy.buyValue, currency)}
          subtitle={
            buy.gainAmount != null
              ? `${buy.gainAmount >= 0 ? "+" : ""}${formatCurrencyCompact(buy.gainAmount, currency)}${
                  buy.buyValue > 0 ? ` (${buy.gainAmount >= 0 ? "+" : ""}${((buy.gainAmount / buy.buyValue) * 100).toFixed(1)}%)` : ""
                } overall`
              : "What you originally paid for what you still hold"
          }
        />
      )}
      <Card
        title={
          <>
            {t("dashboard.unrealizedGains")}
            <InfoTip term="unrealized" />
          </>
        }
        value={formatCurrencyCompact(dashboard.unrealizedGain, currency)}
        subtitle={t("dashboard.unrealizedGainsSubtitle")}
      />
      <Card
        title={
          <>
            {t("dashboard.realizedGains")}
            <InfoTip term="realized" />
          </>
        }
        value={formatCurrencyCompact(dashboard.realizedGain, currency)}
        subtitle={t("dashboard.realizedGainsSubtitle")}
      />
    </div>
  );
}
