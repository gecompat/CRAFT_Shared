CREATE TABLE dbo.craft_resource_pool (
    pool_id varchar(63) COLLATE Latin1_General_100_BIN2 NOT NULL PRIMARY KEY,
    state nvarchar(max) NOT NULL,
    CONSTRAINT craft_resource_pool_json CHECK (ISJSON(state) = 1)
);

CREATE TABLE dbo.craft_resource_attempt (
    pool_id varchar(63) COLLATE Latin1_General_100_BIN2 NOT NULL,
    attempt_id nvarchar(160) COLLATE Latin1_General_100_BIN2 NOT NULL,
    CONSTRAINT craft_resource_attempt_once PRIMARY KEY (pool_id, attempt_id),
    CONSTRAINT craft_resource_attempt_pool FOREIGN KEY (pool_id)
        REFERENCES dbo.craft_resource_pool (pool_id) ON DELETE CASCADE
);
