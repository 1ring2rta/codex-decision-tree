//! One view per native sidebar. A view can be hidden without changing the recorder.
//! The model never owns focus, changes alignment, or submits a user message.
use super::sidebar::{PaneFocus, SidebarContent};
use super::{App, AppServerSession, side_pane};
use crate::bottom_pane::{TextArea, TextAreaState};
use crate::custom_terminal::Frame;
use crate::tui::{Tui, TuiEvent};
use codex_state::decisions::{Entry, Stage, Store};
use crossterm::event::{KeyCode, KeyEventKind, KeyModifiers, MouseButton, MouseEventKind};
use ratatui::layout::{Margin, Rect};
use ratatui::style::{Color, Style, Stylize};
use ratatui::text::{Line, Span};
use ratatui::widgets::{Clear, StatefulWidgetRef, Widget};
use std::collections::{HashMap, HashSet};
use std::time::{Duration, Instant, SystemTime};

#[derive(Clone, Debug, Eq, PartialEq, Hash)]
enum Target {
    Branch(Vec<String>),
    Row(u64),
    Switch,
}

struct Edit {
    original: Entry,
    field: TextArea,
    state: TextAreaState,
    replace: bool,
}
impl Edit {
    fn new(row: Entry) -> Self {
        let mut field = TextArea::default();
        let text = row.correction.as_ref().unwrap_or(&row.value.decision);
        field.set_text_clearing_elements(text);
        field.set_cursor(text.len());
        Self {
            original: row,
            field,
            state: TextAreaState::default(),
            replace: true,
        }
    }
    fn start_typing(&mut self) {
        if self.replace {
            self.field.set_text_clearing_elements("");
            self.replace = false;
        }
    }
}
#[derive(Default)]
pub(super) struct Panel {
    checked: Option<Instant>,
    running: bool,
    stamp: Option<SystemTime>,
    enabled: bool,
    entries: Vec<Entry>,
    visible: Vec<Target>,
    totals: HashMap<Vec<String>, usize>,
    selection: usize,
    expanded: HashSet<Vec<String>>,
    history: bool,
    editor: Option<Edit>,
    scroll: usize,
    detail_offset: usize,
    detail_page: usize,
    note: String,
    hits: Vec<(u16, usize)>,
}
impl Panel {
    fn current(&self) -> Option<&Target> {
        self.visible.get(self.selection)
    }
    fn row(&self, id: u64) -> Option<&Entry> {
        let index = self
            .entries
            .binary_search_by_key(&id, |entry| entry.id)
            .ok()?;
        self.entries.get(index)
    }
    fn rebuild(&mut self) {
        let prior = self.current().cloned();
        let mut roots: Vec<Target> = vec![];
        let mut children: HashMap<Vec<String>, Vec<Target>> = HashMap::new();
        let mut totals = HashMap::new();
        if self.history && self.entries.iter().all(|r| !r.aligned) {
            self.history = false;
        }
        for r in self.entries.iter().filter(|e| e.aligned == self.history) {
            let mut path = vec![];
            for name in &r.value.group {
                let mut next = path.clone();
                next.push(name.clone());
                let n = totals.entry(next.clone()).or_insert(0);
                if *n == 0 {
                    children
                        .entry(path)
                        .or_default()
                        .push(Target::Branch(next.clone()));
                }
                *n += 1;
                path = next;
            }
            children.entry(path).or_default().push(Target::Row(r.id));
        }
        fn flatten(
            parent: &[String],
            children: &HashMap<Vec<String>, Vec<Target>>,
            open: &HashSet<Vec<String>>,
            out: &mut Vec<Target>,
        ) {
            for node in children.get(parent).into_iter().flatten() {
                out.push(node.clone());
                if let Target::Branch(path) = node
                    && open.contains(path)
                {
                    flatten(path, children, open, out);
                }
            }
        }
        flatten(&[], &children, &self.expanded, &mut roots);
        if self.history || self.entries.iter().any(|r| r.aligned) {
            roots.push(Target::Switch);
        }
        self.visible = roots;
        self.totals = totals;
        self.selection = prior
            .and_then(|node| self.visible.iter().position(|n| n == &node))
            .unwrap_or(self.selection.min(self.visible.len().saturating_sub(1)));
    }
    async fn refresh(&mut self, store: &Store, force: bool) -> anyhow::Result<()> {
        self.checked = Some(Instant::now());
        self.enabled = store.enabled();
        let stamp = store.stamp();
        if force || stamp != self.stamp {
            let next = store.read().await?;
            if let Some(edit) = &self.editor
                && next.iter().find(|e| e.id == edit.original.id) != Some(&edit.original)
            {
                self.note = "记录已变更 · Esc 后重新查看".into();
                return Ok(());
            }
            if self.entries.iter().any(|r| r.correction.is_some())
                && !next.iter().any(|r| r.correction.is_some())
            {
                self.note.clear();
            }
            self.stamp = stamp;
            self.entries = next;
            self.rebuild();
        }
        Ok(())
    }
    fn navigate(&mut self, step: isize) {
        self.note.clear();
        self.detail_offset = 0;
        self.selection = self
            .selection
            .saturating_add_signed(step)
            .min(self.visible.len().saturating_sub(1));
    }
    fn label(&self, n: &Target) -> (usize, String, String, Color) {
        match n {
            Target::Branch(path) => (
                path.len().saturating_sub(1),
                format!(
                    "{} {}",
                    if self.expanded.contains(path) {
                        "▾"
                    } else {
                        "▸"
                    },
                    path.last().map(String::as_str).unwrap_or_default()
                ),
                format!("{}", self.totals[path]),
                Color::Cyan,
            ),
            Target::Row(id) => {
                let r = self.row(*id).expect("row in tree");
                let (state, color) = if r.correction.is_some() {
                    ("待确认", Color::Yellow)
                } else {
                    match r.value.stage {
                        Stage::Planned => ("拟定", Color::DarkGray),
                        Stage::Running => ("进行中", Color::Cyan),
                        Stage::Applied => ("已执行", Color::Green),
                    }
                };
                (
                    r.value.group.len(),
                    format!("D{:02} {}", r.id, r.value.decision),
                    state.into(),
                    color,
                )
            }
            Target::Switch => (
                0,
                if self.history {
                    "‹ 返回待对齐".into()
                } else {
                    format!(
                        "✓ 已对齐  {}",
                        self.entries.iter().filter(|r| r.aligned).count()
                    )
                },
                String::new(),
                Color::Green,
            ),
        }
    }

    pub(super) fn paint(
        &mut self,
        area: Rect,
        frame: &mut Frame<'_>,
        focused: bool,
        resize: Option<&str>,
    ) {
        use unicode_width::UnicodeWidthStr;
        let area = side_pane::tab_and_body(area)[1];
        Clear.render(area, frame.buffer);
        let area = area.inner(Margin::new(1, 0));
        if area.width < 5 || area.height < 3 {
            return;
        }
        let count = self
            .entries
            .iter()
            .filter(|e| e.aligned == self.history)
            .count();
        let caption = if self.history {
            "已对齐"
        } else {
            "待对齐"
        };
        let mode = if self.enabled { "ON" } else { "OFF" };
        let line_at = |y| Rect::new(area.x, y, area.width, 1);
        Line::from(vec![
            Span::styled(format!("{caption} · {count}  "), Style::new().bold()),
            Span::styled(
                mode,
                if self.enabled {
                    Style::new().green()
                } else {
                    Style::new().dim()
                },
            ),
        ])
        .render(line_at(area.y), frame.buffer);
        let hint = if let Some(h) = resize {
            h
        } else if !focused {
            "→ 进入侧栏"
        } else if self.editor.is_some() {
            "Enter 发送 · Esc 取消"
        } else if !self.enabled {
            "只读 · ← 返回 · /decisions on 开启"
        } else if matches!(self.current(), Some(Target::Row(_))) {
            if self.history {
                "Enter 恢复 · ← 对话 · Esc 收起"
            } else {
                "Enter 纠正 · Space 对齐 · ← 返回"
            }
        } else {
            "↑↓ 选择 · Enter 展开/收起 · ← 返回"
        };
        Line::from(hint)
            .dim()
            .render(line_at(area.bottom() - 1), frame.buffer);
        let mut bottom = area.bottom() - 1;
        if !self.note.is_empty() && bottom > area.y + 2 {
            bottom -= 1;
            Line::from(self.note.as_str())
                .yellow()
                .render(line_at(bottom), frame.buffer);
        }
        let top = area.y + 1;
        let editor_h = if let Some(edit) = self.editor.as_ref() {
            edit.field
                .desired_height(area.width)
                .clamp(1, 5)
                .min((bottom - top).saturating_sub(2))
        } else {
            0
        };
        if editor_h > 0 {
            bottom -= editor_h;
            let rect = Rect::new(area.x, bottom, area.width, editor_h);
            if let Some(edit) = self.editor.as_mut() {
                StatefulWidgetRef::render_ref(&&edit.field, rect, frame.buffer, &mut edit.state);
                if edit.replace {
                    frame.buffer.set_style(rect, Style::new().reversed());
                }
                if focused {
                    frame.cursor_position = edit
                        .field
                        .cursor_pos_with_state(rect, edit.state)
                        .map(Into::into);
                }
            }
            bottom -= 1;
            Line::from("作为用户消息发给 Main")
                .cyan()
                .render(line_at(bottom), frame.buffer);
        }
        let height = usize::from(bottom - top);
        let width = usize::from(area.width);
        let mut lines: Vec<(usize, Line<'static>)> = vec![];
        let mut highlight = 0;
        for (i, n) in self.visible.iter().enumerate() {
            if self.selection == i {
                highlight = lines.len();
            }
            let (depth, name, suffix, color) = self.label(n);
            let indent = " ".repeat((depth * 2).min(width / 3));
            let prefix = if self.selection == i { "› " } else { "  " };
            let available = width
                .saturating_sub(indent.len() + 2 + suffix.width() + 1)
                .max(1);
            let style = if i == self.selection && focused {
                Style::new().reversed()
            } else if i == self.selection {
                Style::new().bold()
            } else {
                Style::new()
            };
            for (part, s) in textwrap::wrap(&name, available).into_iter().enumerate() {
                let line = if part == 0 {
                    let gap = " ".repeat(available.saturating_sub(s.width()) + 1);
                    Line::from(vec![
                        Span::raw(format!("{prefix}{indent}{s}{gap}")),
                        Span::styled(suffix.clone(), Style::new().fg(color)),
                    ])
                } else {
                    Line::from(format!("  {indent}{s}"))
                };
                lines.push((i, line.style(style)));
            }
            if self.selection == i
                && let Target::Row(id) = n
                && let Some(row) = self.row(*id)
            {
                for (label, v) in [
                    ("依据", Some(&row.value.reason)),
                    ("影响", Some(&row.value.impact)),
                    ("纠正", row.correction.as_ref()),
                ] {
                    if let Some(v) = v {
                        for text in
                            textwrap::wrap(&format!("{label}  {v}"), width.saturating_sub(2).max(1))
                        {
                            let line = Line::from(format!("  {text}"));
                            lines.push((
                                i,
                                if label == "纠正" {
                                    line.yellow()
                                } else {
                                    line.dim()
                                },
                            ));
                        }
                    }
                }
            }
        }
        self.hits.clear();
        if self.visible.is_empty() {
            let msg = if !self.enabled {
                "/decisions on 开始记录"
            } else {
                "暂无待对齐的决定"
            };
            Line::from(msg).dim().render(line_at(top), frame.buffer);
        }
        let end = lines
            .iter()
            .rposition(|(i, _)| *i == self.selection)
            .unwrap_or(0);
        let overflow = (end + 1).saturating_sub(highlight + height);
        self.detail_page = height.saturating_sub(1).max(1);
        self.detail_offset = self.detail_offset.min(overflow);
        if overflow > 0 && focused && self.editor.is_none() {
            Line::from("PgUp/PgDn 翻页 · Enter 操作 · ← 返回")
                .dim()
                .render(line_at(area.bottom() - 1), frame.buffer);
        }
        self.scroll = self
            .scroll
            .max((end + 1).saturating_sub(height))
            .min(highlight + self.detail_offset)
            .min(lines.len().saturating_sub(height));
        for (offset, (index, line)) in lines.into_iter().skip(self.scroll).take(height).enumerate()
        {
            let y = top + offset as u16;
            self.hits.push((y, index));
            line.render(line_at(y), frame.buffer);
        }
    }
}

impl App {
    fn decision_store(&self, server: &AppServerSession) -> Option<Store> {
        let id = self.chat_widget.thread_id()?;
        if server.uses_remote_workspace()
            || self.sidebar_parent() != Some(id)
            || self.thread_views.current().root_thread_id() != Some(id)
        {
            return None;
        }
        Some(Store::new(self.config.codex_home.as_path(), id))
    }

    pub(super) async fn open_decisions(
        &mut self,
        tui: &mut Tui,
        server: &AppServerSession,
        mode: Option<bool>,
    ) {
        if !self.side_retention_enabled(tui) {
            self.chat_widget
                .add_error_message("Decisions 需要全屏工作区，请用 /tui 切换后重启。".into());
            return;
        }
        let Some(store) = self.decision_store(server) else {
            self.chat_widget
                .add_error_message("请在本地 Main 对话中使用 /decisions。".into());
            return;
        };
        if let Some(on) = mode
            && let Err(e) = store.set_enabled(on).await
        {
            self.chat_widget
                .add_error_message(format!("Decisions: {e}"));
            return;
        }
        let pane = self.sidebar_mut();
        if let Err(e) = pane.decisions.refresh(&store, true).await {
            self.chat_widget
                .add_error_message(format!("Decisions: {e}"));
            return;
        }
        if mode == Some(false) {
            pane.decisions.editor = None;
            pane.remove_decisions();
            self.chat_widget
                .add_info_message("Decisions 已关闭，保留本会话记录。".into(), None);
        } else {
            self.zoomed_thread = None;
            let focus = if mode == Some(true)
                && tui.terminal.last_known_screen_size.width >= side_pane::MIN_SPLIT_WIDTH
            {
                PaneFocus::Main
            } else {
                PaneFocus::Sidebar
            };
            self.sidebar_mut().show(SidebarContent::Decisions, focus);
        }
        tui.frame_requester().schedule_frame();
    }

    // Observe database changes on normal paints. No watcher or polling service.
    pub(super) async fn refresh_decisions(&mut self, tui: &Tui, server: &AppServerSession) {
        if !self.side_retention_enabled(tui) {
            return;
        }
        let running = self.chat_widget.is_agent_turn_running();
        if let Some(pane) = self.sidebar()
            && let Some(t) = pane.decisions.checked
        {
            if pane.visible_content() != Some(SidebarContent::Decisions) {
                return;
            }
            if running && pane.decisions.running && t.elapsed() < Duration::from_millis(400) {
                tui.frame_requester()
                    .schedule_frame_in(Duration::from_millis(420));
                return;
            }
        }
        let Some(store) = self.decision_store(server) else {
            return;
        };
        let pane = self.sidebar_mut();
        pane.decisions.running = running;
        if pane.decisions.checked.is_none() {
            pane.decisions.checked = Some(Instant::now());
            if store.enabled()
                && pane.visible_content().is_none()
                && pane.hidden_content().is_none()
            {
                pane.show(SidebarContent::Decisions, PaneFocus::Main);
            }
        }
        if pane.visible_content() != Some(SidebarContent::Decisions) {
            return;
        }
        if let Err(e) = pane.decisions.refresh(&store, false).await {
            pane.decisions.note = format!("读取失败 · {e}");
        }
    }
    pub(super) async fn handle_decisions(
        &mut self,
        tui: &mut Tui,
        server: &mut AppServerSession,
        event: &TuiEvent,
    ) -> bool {
        let Some(pane) = self.sidebar() else {
            return false;
        };
        let active = pane.visible_content() == Some(SidebarContent::Decisions);
        let hidden =
            pane.decisions.enabled && pane.hidden_content() == Some(SidebarContent::Decisions);
        if (!active && !hidden)
            || self.pane_resize.is_some()
            || self.overlay.is_some()
            || self.workspace_center_owns_input()
        {
            return false;
        }
        if !self.sidebar_has_focus() {
            if let TuiEvent::Key(key) = event
                && key.kind == KeyEventKind::Press
                && key.code == KeyCode::Right
                && key.modifiers.is_empty()
                && self.chat_widget.no_modal_or_popup_active()
            {
                let (_, draft) = self.chat_widget.side_draft();
                if draft.mouse_selection_range().is_none()
                    && draft.cursor() == draft.text().len()
                    && !draft.is_vim_enabled()
                    && !draft.text().starts_with('/')
                {
                    self.sidebar_mut()
                        .show(SidebarContent::Decisions, PaneFocus::Sidebar);
                    tui.frame_requester().schedule_frame();
                    return true;
                }
            }
            if !matches!(event, TuiEvent::Mouse(_)) {
                return false;
            }
        }
        if !active {
            return false;
        }
        if let TuiEvent::Mouse(m) = event {
            let Some(area) = self.conversation_frame.panel_area() else {
                return false;
            };
            if m.row <= area.y || !area.contains((m.column, m.row).into()) {
                return false;
            }
            let pane = self.sidebar_mut();
            if pane.decisions.editor.is_some() {
                return true;
            }
            match m.kind {
                MouseEventKind::Down(MouseButton::Left) => {
                    let index = pane
                        .decisions
                        .hits
                        .iter()
                        .find(|(y, _)| *y == m.row)
                        .map(|(_, i)| *i);
                    pane.show(SidebarContent::Decisions, PaneFocus::Sidebar);
                    if let Some(index) = index {
                        pane.decisions.selection = index;
                        pane.decisions.detail_offset = 0;
                        if !matches!(pane.decisions.current(), Some(Target::Row(_))) {
                            self.activate_decision(server, false).await;
                        }
                    }
                }
                MouseEventKind::ScrollUp => pane.decisions.navigate(-1),
                MouseEventKind::ScrollDown => pane.decisions.navigate(1),
                _ => {}
            }
            tui.frame_requester().schedule_frame();
            return true;
        }
        if let TuiEvent::Paste(text) = event {
            if let Some(edit) = &mut self.sidebar_mut().decisions.editor {
                edit.start_typing();
                let s = text.split_whitespace().collect::<Vec<_>>().join(" ");
                edit.field.insert_str_at(edit.field.cursor(), &s);
                tui.frame_requester().schedule_frame();
            }
            return true;
        }
        let TuiEvent::Key(key) = event else {
            return false;
        };
        if key.kind == KeyEventKind::Release {
            return true;
        }
        let plain = key.modifiers == KeyModifiers::NONE;
        let press = key.kind == KeyEventKind::Press;
        let panel = &mut self.sidebar_mut().decisions;
        if let Some(edit) = &mut panel.editor {
            match key.code {
                KeyCode::Esc if plain && press => {
                    panel.editor = None;
                    panel.note.clear();
                    panel.stamp = None;
                }
                KeyCode::Enter if plain && press => self.send_decision(server).await,
                KeyCode::Enter | KeyCode::Esc => {}
                _ => {
                    if matches!(
                        key.code,
                        KeyCode::Char(_) | KeyCode::Backspace | KeyCode::Delete
                    ) && (plain || key.modifiers == KeyModifiers::SHIFT)
                    {
                        edit.start_typing()
                    } else {
                        edit.replace = false;
                    }
                    edit.field.input(*key);
                }
            }
        } else if plain {
            match key.code {
                KeyCode::Esc if press => self.sidebar_mut().hide(),
                KeyCode::Left if press => self
                    .sidebar_mut()
                    .show(SidebarContent::Decisions, PaneFocus::Main),
                KeyCode::Down => panel.navigate(1),
                KeyCode::Up => panel.navigate(-1),
                KeyCode::PageUp => {
                    panel.detail_offset = panel.detail_offset.saturating_sub(panel.detail_page)
                }
                KeyCode::PageDown => {
                    panel.detail_offset = panel.detail_offset.saturating_add(panel.detail_page)
                }
                KeyCode::Home => panel.navigate(-(panel.selection as isize)),
                KeyCode::End => panel.navigate(panel.visible.len() as isize),
                KeyCode::Enter | KeyCode::Char(' ') if press => {
                    self.activate_decision(server, key.code == KeyCode::Char(' '))
                        .await
                }
                _ => {}
            }
        } else if key.modifiers.contains(KeyModifiers::CONTROL) && key.code == KeyCode::Char('c') {
            self.sidebar_mut().hide();
        }
        tui.frame_requester().schedule_frame();
        true
    }
    async fn activate_decision(&mut self, server: &AppServerSession, align: bool) {
        let Some(store) = self.decision_store(server) else {
            return;
        };
        let panel = &mut self.sidebar_mut().decisions;
        panel.note.clear();
        panel.detail_offset = 0;
        match panel.current().cloned() {
            Some(Target::Branch(path)) => {
                if !panel.expanded.remove(&path) {
                    panel.expanded.insert(path);
                }
                panel.rebuild();
            }
            Some(Target::Switch) => {
                panel.history = !panel.history;
                panel.selection = 0;
                panel.visible.clear();
                panel.scroll = 0;
                panel.rebuild();
            }
            Some(Target::Row(id)) if panel.enabled => {
                let Some(row) = panel.row(id).cloned() else {
                    return;
                };
                if align || panel.history {
                    let result = store.change(&row, None).await;
                    panel.note = if let Err(e) = result {
                        e.to_string()
                    } else if row.aligned {
                        "已恢复".into()
                    } else {
                        "已移出 · 可在已对齐中恢复".into()
                    };
                    if let Err(e) = panel.refresh(&store, true).await {
                        panel.note = e.to_string();
                    }
                } else {
                    panel.editor = Some(Edit::new(row));
                }
            }
            _ => {}
        }
    }
    async fn send_decision(&mut self, server: &AppServerSession) {
        let Some(store) = self.decision_store(server) else {
            return;
        };
        let panel = &mut self.sidebar_mut().decisions;
        let Some(edit) = panel.editor.as_ref() else {
            return;
        };
        let row = edit.original.clone();
        let text = edit.field.text().trim().to_owned();
        if text.is_empty() || text == *row.correction.as_ref().unwrap_or(&row.value.decision) {
            panel.note = "请修改内容后再发送".into();
            return;
        }
        if let Err(e) = store.change(&row, Some(text.clone())).await {
            panel.note = e.to_string();
            return;
        }
        // Only user-entered text and a stable reference belong in the user role.
        let message = format!(
            "纠正 D{:02}（revision {}）\n{}",
            row.id,
            row.revision + 1,
            text
        );
        let mut editor = panel.editor.take();
        // Use the normal user-turn path (including steer, admission checks, and queue).
        // Never write into the main composer or treat a correction as a slash/shell command.
        let accepted = self.chat_widget.submit_decision_correction(message);
        let panel = &mut self.sidebar_mut().decisions;
        if accepted {
            panel.note = "已提交 · 等待 Main 确认".into();
        } else {
            match store.reject_submission(&row, &text).await {
                Ok(()) => {
                    if let Some(e) = &mut editor {
                        e.original.revision += 2;
                    }
                    panel.note = "提交失败 · 请检查对话后重试".into();
                }
                Err(err) => panel.note = format!("提交失败 · {err}"),
            }
            panel.editor = editor;
        }
        if let Err(e) = panel.refresh(&store, true).await {
            panel.note = e.to_string();
        }
    }
}
