# 月額予算と通知。金額・しきい値は変数。
# 通知は既定の請求管理者に届く（Pub/Sub は使わない）。
resource "google_billing_budget" "monthly" {
  billing_account = var.billing_account
  display_name    = "remo-trace monthly"

  budget_filter {
    projects = ["projects/${var.project_id}"]
  }

  amount {
    specified_amount {
      currency_code = var.budget_currency_code
      units         = tostring(var.budget_amount_usd)
    }
  }

  dynamic "threshold_rules" {
    for_each = var.budget_threshold_percents

    content {
      threshold_percent = threshold_rules.value
      spend_basis       = "CURRENT_SPEND"
    }
  }
}
