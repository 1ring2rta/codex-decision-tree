//! Local, independent per-thread decisions. The log is append-only; concurrent
//! terminal windows and model calls reconcile under a short SQLite write lock.
use anyhow::{Result, bail, ensure};
use codex_protocol::ThreadId;
use serde::{Deserialize, Serialize};
use sqlx::sqlite::SqliteConnectOptions;
use sqlx::{ConnectOptions, Connection, SqliteConnection};
use std::path::{Path, PathBuf};
use std::time::Duration;

#[derive(Clone, Debug)]
pub struct Store(PathBuf);

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Stage {
    Planned,
    Running,
    Applied,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Proposal {
    #[serde(default)]
    pub group: Vec<String>,
    pub decision: String,
    pub reason: String,
    pub impact: String,
    pub stage: Stage,
}
#[derive(Debug, Deserialize)]
pub struct Update {
    pub id: Option<u64>,
    pub revision: Option<u64>,
    #[serde(flatten)]
    pub value: Proposal,
}
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct Entry {
    pub id: u64,
    pub revision: u64,
    pub value: Proposal,
    pub correction: Option<String>,
    pub aligned: bool,
}

fn clean(s: &str, max: usize) -> Result<()> {
    ensure!(
        !s.trim().is_empty()
            && s.chars().count() <= max
            && !s
                .chars()
                .any(|c| c.is_control()
                    || matches!(c,'\u{202a}'..='\u{202e}'|'\u{2066}'..='\u{2069}')),
        "Use short nonempty text without control characters (limit {max})."
    );
    Ok(())
}
impl Proposal {
    fn validate(&self) -> Result<()> {
        ensure!(self.group.len() <= 12, "Too many group levels.");
        for part in &self.group {
            clean(part, 64)?;
        }
        clean(&self.decision, 240)?;
        clean(&self.reason, 400)?;
        clean(&self.impact, 400)
    }
}

impl Store {
    pub fn new(home: &Path, thread: ThreadId) -> Self {
        Self(home.join("decisions").join(thread.to_string()))
    }
    fn database(&self) -> PathBuf {
        self.0.join("board.sqlite3")
    }
    fn flag(&self) -> PathBuf {
        self.0.join("enabled")
    }
    pub fn enabled(&self) -> bool {
        self.flag().is_file()
    }
    pub fn stamp(&self) -> Option<std::time::SystemTime> {
        self.database().metadata().ok()?.modified().ok()
    }
    async fn connect(&self, create: bool) -> Result<SqliteConnection> {
        let conn = SqliteConnectOptions::new()
            .filename(self.database())
            .create_if_missing(create)
            .busy_timeout(Duration::from_millis(800))
            .connect()
            .await?;
        Ok(conn)
    }
    pub async fn set_enabled(&self, on: bool) -> Result<()> {
        if !on && !self.0.exists() {
            return Ok(());
        }
        let mut dirs = std::fs::DirBuilder::new();
        dirs.recursive(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::DirBuilderExt;
            dirs.mode(0o700);
        }
        dirs.create(&self.0)?;
        let mut db = self.connect(true).await?;
        let mut tx = db.begin_with("BEGIN IMMEDIATE").await?;
        sqlx::query("CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY, id INTEGER NOT NULL, payload TEXT NOT NULL, created INTEGER NOT NULL DEFAULT (unixepoch()))")
            .execute(&mut *tx).await?;
        sqlx::query("CREATE INDEX IF NOT EXISTS by_id ON events(id,seq)")
            .execute(&mut *tx)
            .await?;
        if on {
            std::fs::write(self.flag(), b"1")?;
        } else if self.enabled() {
            std::fs::remove_file(self.flag())?;
        }
        tx.commit().await?;
        Ok(())
    }
    async fn current(db: &mut SqliteConnection) -> Result<Vec<Entry>> {
        let data=sqlx::query_scalar::<_,String>("SELECT payload FROM events WHERE seq IN (SELECT MAX(seq) FROM events GROUP BY id) ORDER BY id")
            .fetch_all(db).await?;
        data.into_iter()
            .map(|s| Ok(serde_json::from_str(&s)?))
            .collect()
    }
    pub async fn read(&self) -> Result<Vec<Entry>> {
        if !self.database().try_exists()? {
            return Ok(vec![]);
        }
        Self::current(&mut self.connect(false).await?).await
    }
    async fn modify<T>(&self, edit: impl FnOnce(&mut Vec<Entry>) -> Result<T>) -> Result<T> {
        let mut db = self.connect(false).await?;
        let mut tx = db.begin_with("BEGIN IMMEDIATE").await?;
        ensure!(self.enabled(), "Decisions is off.");
        let old = Self::current(&mut tx).await?;
        let mut rows = old.clone();
        let out = edit(&mut rows)?;
        for (i, row) in rows.iter().enumerate() {
            if Some(row) != old.get(i) {
                sqlx::query("INSERT INTO events(id,payload) VALUES(?,?)")
                    .bind(i64::try_from(row.id)?)
                    .bind(serde_json::to_string(row)?)
                    .execute(&mut *tx)
                    .await?;
            }
        }
        tx.commit().await?;
        Ok(out)
    }
    pub async fn record(&self, changes: Vec<Update>) -> Result<Vec<(u64, u64)>> {
        ensure!(
            !changes.is_empty() && changes.len() <= 24,
            "Use 1 to 24 decisions per batch."
        );
        self.modify(move |rows| {
            let mut receipt = Vec::new();
            for Update {
                id,
                revision,
                value,
            } in changes
            {
                value.validate()?;
                let target = if let Some(id) = id {
                    let Some(row) = rows.iter_mut().find(|r| r.id == id) else {
                        bail!("Unknown decision D{id}.")
                    };
                    if row.value != value || row.correction.is_some() {
                        ensure!(
                            Some(row.revision) == revision,
                            "D{id} changed. Read the latest revision first."
                        );
                        if row.value.decision != value.decision {
                            row.aligned = false;
                        }
                        row.value = value;
                        row.revision += 1;
                        row.correction = None;
                    }
                    row
                } else if let Some(i) = rows.iter().position(|r| {
                    r.value.group == value.group && r.value.decision == value.decision
                }) {
                    &rows[i]
                } else {
                    let idx = rows.len();
                    rows.push(Entry {
                        id: idx as u64 + 1,
                        revision: 1,
                        value,
                        correction: None,
                        aligned: false,
                    });
                    &rows[idx]
                };
                receipt.push((target.id, target.revision));
            }
            Ok(receipt)
        })
        .await
    }
    pub async fn change(&self, original: &Entry, correction: Option<String>) -> Result<()> {
        self.modify(move |rows| {
            let Some(row) = rows.iter_mut().find(|r| r.id == original.id) else {
                bail!("Decision missing")
            };
            ensure!(
                row.revision == original.revision,
                "记录已变更，请重新查看后再操作"
            );
            if let Some(text) = correction {
                ensure!(!row.aligned, "已归档，请先恢复");
                clean(&text, 1200)?;
                row.correction = Some(text);
            } else {
                row.aligned = !row.aligned;
            }
            row.revision += 1;
            Ok(())
        })
        .await
    }
    // Only undo our own pending edit, never an intervening update from another view.
    pub async fn reject_submission(&self, original: &Entry, text: &str) -> Result<()> {
        self.modify(move |rows| {
            let Some(row) = rows.iter_mut().find(|r| r.id == original.id) else {
                bail!("Decision missing")
            };
            ensure!(
                row.revision == original.revision + 1 && row.correction.as_deref() == Some(text),
                "记录已变更，请重新查看后再操作"
            );
            row.correction = original.correction.clone();
            row.revision += 1;
            Ok(())
        })
        .await
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn choice(text: &str) -> Update {
        serde_json::from_value(serde_json::json!({
            "group":["输出","格式"], "decision":text,"reason":"简化导出","impact":"单一格式","stage":"planned"
        })).unwrap()
    }

    #[tokio::test]
    async fn thread_isolation_persistence_and_disable() -> Result<()> {
        let home = tempfile::tempdir()?;
        let thread = ThreadId::new();
        let store = Store::new(home.path(), thread);
        let other = Store::new(home.path(), ThreadId::new());
        assert!(store.read().await?.is_empty());
        assert!(!home.path().join("decisions").exists());
        store.set_enabled(true).await?;
        assert_eq!(store.record(vec![choice("CSV")]).await?, vec![(1, 1)]);
        assert!(!other.enabled());
        assert!(other.read().await?.is_empty());
        let resumed = Store::new(home.path(), thread);
        assert!(resumed.enabled());
        resumed.set_enabled(false).await?;
        assert!(store.record(vec![choice("JSON")]).await.is_err());
        assert_eq!(resumed.read().await?.len(), 1);
        Ok(())
    }

    #[tokio::test]
    async fn atomic_validation_and_deduplication() -> Result<()> {
        let home = tempfile::tempdir()?;
        let s = Store::new(home.path(), ThreadId::new());
        s.set_enabled(true).await?;
        assert!(
            s.record(vec![choice("a"), choice("\x1b[0m")])
                .await
                .is_err()
        );
        assert!(s.read().await?.is_empty());
        let (a, b) = tokio::join!(s.record(vec![choice("a")]), s.record(vec![choice("a")]));
        assert_eq!(a?, b?);
        assert_eq!(s.read().await?.len(), 1);
        Ok(())
    }

    #[tokio::test]
    async fn rejection_does_not_overwrite_newer_edits() -> Result<()> {
        let home = tempfile::tempdir()?;
        let s = Store::new(home.path(), ThreadId::new());
        s.set_enabled(true).await?;
        s.record(vec![choice("CSV")]).await?;
        let initial = s.read().await?.remove(0);
        s.change(&initial, Some("JSON".into())).await?;
        s.reject_submission(&initial, "JSON").await?;
        let fresh = s.read().await?.remove(0);
        assert_eq!(fresh.correction, None);
        s.change(&fresh, Some("XML".into())).await?;
        assert!(s.reject_submission(&initial, "JSON").await.is_err());
        assert_eq!(s.read().await?[0].correction.as_deref(), Some("XML"));
        Ok(())
    }

    #[tokio::test]
    async fn correction_revision_and_archive() -> Result<()> {
        let home = tempfile::tempdir()?;
        let s = Store::new(home.path(), ThreadId::new());
        s.set_enabled(true).await?;
        s.record(vec![choice("CSV")]).await?;
        let initial = s.read().await?.remove(0);
        s.change(&initial, Some("JSON".into())).await?;
        assert!(s.change(&initial, None).await.is_err());
        let latest = s.read().await?.remove(0);
        assert_eq!(latest.correction.as_deref(), Some("JSON"));
        let revise = |v| Update {
            id: Some(1),
            revision: Some(v),
            ..choice("JSON")
        };
        assert!(s.record(vec![revise(1)]).await.is_err());
        s.record(vec![revise(2)]).await?;
        let fixed = s.read().await?.remove(0);
        assert_eq!(fixed.correction, None);
        s.change(&fixed, None).await?;
        let archived = s.read().await?.remove(0);
        assert!(archived.aligned);
        s.change(&archived, None).await?;
        assert!(!s.read().await?[0].aligned);
        Ok(())
    }
}
