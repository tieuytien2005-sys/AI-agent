-- RAG 4 Phần 0.4: Bổ sung thông số hệ số cảnh báo trung bình theo ROP (alerts.medium_rop_multiplier)
INSERT INTO system_settings (
    key, value, value_type, group_key, label_vi, description_vi, constraints, default_value, affects_alerts
) VALUES (
    'alerts.medium_rop_multiplier',
    '1.3'::jsonb,
    'float',
    'alerts',
    'Hệ số cảnh báo trung bình theo ROP',
    'Tổng tồn ≤ hệ số này × ROP sẽ được xếp mức rủi ro Trung bình (bước 0,1; phải nhỏ hơn hệ số cảnh báo thấp).',
    '{"min": 1.0, "max": 3.0, "step": 0.1, "lt_key": "alerts.warning_rop_multiplier"}'::jsonb,
    '1.3'::jsonb,
    TRUE
)
ON CONFLICT (key) DO NOTHING;
