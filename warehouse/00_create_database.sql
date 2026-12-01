-- Phase 1: create the SentinelBank database.
-- Safe to re-run: only creates the database if it does not already exist,
-- so it never touches existing data. Run this once, before 01_schemas.sql.
IF DB_ID('SentinelBank') IS NULL
    CREATE DATABASE SentinelBank;
GO
