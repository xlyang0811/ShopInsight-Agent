-- 京东独立库 DDL（参数化：{db} 由脚本显式替换，脚本会先核验当前库）
-- 所有表按 {batch} 批次命名，发布用受控视图切换，rollback 切映射即可
SET NAMES utf8mb4;

CREATE TABLE IF NOT EXISTS {db}.jd_import_runs (
  batch_id        VARCHAR(32) PRIMARY KEY,
  file_hashes     JSON NOT NULL,
  mapping_version VARCHAR(16) NOT NULL,
  metric_version  VARCHAR(16) NOT NULL,
  started_at      DATETIME NOT NULL,
  finished_at     DATETIME NULL,
  status          VARCHAR(16) NOT NULL,
  row_counts      JSON NULL,
  fact_table      VARCHAR(64) NULL,
  dim_sku_table   VARCHAR(64) NULL,
  dim_user_table  VARCHAR(64) NULL,
  note            TEXT NULL
) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci;

CREATE TABLE IF NOT EXISTS {db}.jd_publish (
  id            TINYINT PRIMARY KEY,
  current_batch VARCHAR(32) NULL,
  updated_at    DATETIME NULL
) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci;
INSERT IGNORE INTO {db}.jd_publish (id, current_batch, updated_at) VALUES (1, NULL, NULL);

CREATE TABLE IF NOT EXISTS {db}.jd_rejects (
  id          BIGINT AUTO_INCREMENT PRIMARY KEY,
  batch_id    VARCHAR(32) NOT NULL,
  source_file VARCHAR(64) NOT NULL,
  line_no     INT NOT NULL,
  field_name  VARCHAR(64) NULL,
  reason      VARCHAR(200) NOT NULL,
  status      VARCHAR(16) NOT NULL DEFAULT 'open',
  KEY idx_batch (batch_id)
) CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci;

-- 暂存表：原始字符串 + 来源行号，可重建
CREATE TABLE IF NOT EXISTS {db}.stg_order_{batch} (
  src_line INT NOT NULL,
  order_ID VARCHAR(32), user_ID VARCHAR(32), sku_ID VARCHAR(32),
  order_date VARCHAR(32), order_time VARCHAR(64), quantity VARCHAR(32),
  type VARCHAR(16), promise VARCHAR(32),
  original_unit_price VARCHAR(64), final_unit_price VARCHAR(64),
  direct_discount_per_unit VARCHAR(64), quantity_discount_per_unit VARCHAR(64),
  bundle_discount_per_unit VARCHAR(64), coupon_discount_per_unit VARCHAR(64),
  gift_item VARCHAR(16), dc_ori VARCHAR(64), dc_des VARCHAR(64),
  PRIMARY KEY (src_line)
) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;

CREATE TABLE IF NOT EXISTS {db}.stg_sku_{batch} (
  src_line INT NOT NULL,
  sku_ID VARCHAR(32), type VARCHAR(16), brand_ID VARCHAR(32),
  attribute1 VARCHAR(64), attribute2 VARCHAR(64),
  activate_date VARCHAR(32), deactivate_date VARCHAR(32),
  PRIMARY KEY (src_line)
) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;

CREATE TABLE IF NOT EXISTS {db}.stg_user_{batch} (
  src_line INT NOT NULL,
  user_ID VARCHAR(32), user_level VARCHAR(16), first_order_month VARCHAR(16),
  plus VARCHAR(16), gender VARCHAR(16), age VARCHAR(32),
  marital_status VARCHAR(32), education VARCHAR(32), city_level VARCHAR(16),
  purchase_power VARCHAR(32),
  PRIMARY KEY (src_line)
) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;

-- 事实候选：每条源明细一行，精确 DECIMAL(20,8) 保留原始精度
CREATE TABLE IF NOT EXISTS {db}.fact_order_item_{batch} (
  row_key      BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  src_line     INT NOT NULL,
  order_ID     VARCHAR(32) NOT NULL,
  user_ID      VARCHAR(32) NOT NULL,
  sku_ID       VARCHAR(32) NOT NULL,
  order_date   DATE NOT NULL,
  order_time   DATETIME NULL,
  quantity     INT NOT NULL,
  type         VARCHAR(8) NOT NULL,
  promise      VARCHAR(32) NULL,
  original_unit_price DECIMAL(20,8) NOT NULL,
  final_unit_price    DECIMAL(20,8) NOT NULL,
  direct_discount_per_unit   DECIMAL(20,8) NOT NULL DEFAULT 0,
  quantity_discount_per_unit DECIMAL(20,8) NOT NULL DEFAULT 0,
  bundle_discount_per_unit   DECIMAL(20,8) NOT NULL DEFAULT 0,
  coupon_discount_per_unit   DECIMAL(20,8) NOT NULL DEFAULT 0,
  gift_item    TINYINT NOT NULL,
  dc_ori       VARCHAR(64) NULL,
  dc_des       VARCHAR(64) NULL,
  line_amount  DECIMAL(20,8) NOT NULL,
  KEY idx_date (order_date), KEY idx_order (order_ID),
  KEY idx_sku (sku_ID), KEY idx_user (user_ID)
) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;

-- 维候选：唯一键已在 inspect 验证（sku 1 个重复键进入 rejects）
CREATE TABLE IF NOT EXISTS {db}.dim_sku_{batch} (
  sku_ID VARCHAR(32) NOT NULL PRIMARY KEY,
  type TINYINT NULL, brand_ID VARCHAR(32) NULL,
  attribute1 DECIMAL(20,8) NULL, attribute2 DECIMAL(20,8) NULL,
  activate_date DATE NULL, deactivate_date DATE NULL
) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;

CREATE TABLE IF NOT EXISTS {db}.dim_user_{batch} (
  user_ID VARCHAR(32) NOT NULL PRIMARY KEY,
  user_level SMALLINT NULL, first_order_month VARCHAR(7) NULL,
  plus TINYINT NULL, gender VARCHAR(8) NULL, age VARCHAR(16) NULL,
  marital_status VARCHAR(16) NULL, education VARCHAR(16) NULL,
  city_level TINYINT NULL, purchase_power VARCHAR(16) NULL
) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin;
