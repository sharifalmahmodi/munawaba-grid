"""Arabic operator sheet: who gets power, what it costs, why (audit-ready)."""
from __future__ import annotations

def arabic_sheet(result, groups, tariff) -> str:
    lines = ["ورقة تشغيل مناوبة - ملخص عادل قابل للتدقيق", "-" * 44,
             f"الوقود المستهلك: {result.diesel_litres:.0f} لتر | تشغيلات المولد: {result.diesel_starts}",
             f"طاقة مخدومة: {result.served_kwh:.0f} ك.و.س | غير مخدومة: {result.unmet_kwh:.0f}",
             f"حمل حرج غير مخدوم: {result.critical_unmet_kwh:.1f} ك.و.س",
             f"أضعف مغذٍّ: {result.worst_group_service:.0%} | عدالة جاين: {result.jain_fairness:.3f}",
             f"الكلفة التشغيلية بالدولار: {result.cost_usd:.0f}", "", "نسبة خدمة كل مغذٍّ:"]
    for g in groups:
        lines.append(f"  {g.id}: {result.service_by_group[g.id]:.0%} "
                     f"({g.subscribers} مشترك × {g.ampere_tier:.0f} أمبير)")
    lines += ["", "القاعدة: الحرج أولًا، ثم الاستحقاق بالأمبير مصححًا بدفتر دين العدالة؛",
              "من قُطع أمس يتقدم اليوم. لا قطع تحت حد الكفاف اليومي."]
    return "\n".join(lines)
