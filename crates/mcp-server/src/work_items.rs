use super::{
    GitHub, date_range,
    details::{Scope, discussion, limit_text},
    first_page, has_more, metadata, page_suffix, validate_repository,
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::BTreeSet;

#[derive(Default, Deserialize, Serialize, schemars::JsonSchema)]
#[serde(rename_all = "lowercase")]
#[schemars(inline)]
enum Kind {
    #[default]
    All,
    Issue,
    Pr,
}

#[derive(Default, Deserialize, Serialize, schemars::JsonSchema)]
#[serde(rename_all = "lowercase")]
#[schemars(inline)]
enum State {
    #[default]
    All,
    Open,
    Closed,
    Merged,
}

#[derive(Default, Deserialize, Serialize, schemars::JsonSchema)]
#[serde(rename_all = "lowercase")]
#[schemars(inline)]
enum SearchScope {
    #[default]
    All,
    Title,
    Body,
    Comments,
}

#[derive(Deserialize, Serialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct SearchQuery {
    repository: String,
    #[serde(default)]
    kind: Kind,
    #[serde(default)]
    state: State,
    #[serde(default)]
    #[schemars(length(max = 39))]
    author: String,
    #[serde(default)]
    #[schemars(length(max = 50))]
    label: String,
    #[serde(default)]
    #[schemars(length(max = 120))]
    keyword: String,
    #[serde(default)]
    scope: SearchScope,
    /// 创建时间下限，ISO 8601。
    #[serde(default)]
    since: String,
    /// 创建时间上限，ISO 8601。
    #[serde(default)]
    until: String,
    #[serde(default = "first_page")]
    #[schemars(range(min = 1, max = 50))]
    page: i32,
}

#[derive(Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct IssueQuery {
    repository: String,
    #[schemars(range(min = 1, max = 2147483647))]
    issue_number: i32,
    /// 讨论与关联时间线的页码。
    #[serde(default = "first_page")]
    #[schemars(range(min = 1, max = 10000))]
    page: i32,
}

impl SearchQuery {
    fn expression(&self) -> Result<String, String> {
        validate_repository(&self.repository)?;
        if !(1..=50).contains(&self.page) {
            return Err("搜索仅支持前 50 页。".into());
        }
        let mut terms = vec![format!("repo:{} is:public", self.repository)];
        match self.kind {
            Kind::Issue if matches!(self.state, State::Merged) => {
                return Err("Issue 没有合并状态。".into());
            }
            Kind::Issue => terms.push("is:issue".into()),
            Kind::Pr => terms.push("is:pr".into()),
            Kind::All => {}
        }
        match self.state {
            State::Open => terms.push("is:open".into()),
            State::Closed => terms.push("is:closed".into()),
            State::Merged => terms.push("is:merged".into()),
            State::All => {}
        }
        if !self.author.is_empty() {
            validate_repository(&format!("{}/x", self.author))?;
            terms.push(format!("author:{}", self.author));
        }
        // 限定符由服务端生成，拒绝能够跳出引号或改变查询范围的输入。
        for (value, limit) in [(&self.label, 50), (&self.keyword, 120)] {
            if value.chars().count() > limit
                || value.contains(['"', '\\'])
                || value.chars().any(char::is_control)
                || value.trim() != value
            {
                return Err("请检查关键词或标签。".into());
            }
        }
        if !self.label.is_empty() {
            terms.push(format!("label:\"{}\"", self.label));
        }
        if !self.keyword.is_empty() {
            terms.push(format!("\"{}\"", self.keyword));
            terms.push(
                match self.scope {
                    SearchScope::All => "in:title,body,comments",
                    SearchScope::Title => "in:title",
                    SearchScope::Body => "in:body",
                    SearchScope::Comments => "in:comments",
                }
                .into(),
            );
        }
        // 重复 created 限定符会放宽范围。双端必须组成同一个闭区间。
        match date_range(&self.since, &self.until)? {
            (Some(start), Some(end)) => terms.push(format!("created:{start}..{end}")),
            (Some(start), None) => terms.push(format!("created:>={start}")),
            (None, Some(end)) => terms.push(format!("created:<={end}")),
            _ => {}
        }
        Ok(terms.join(" "))
    }
}

#[derive(Deserialize)]
struct WorkItem {
    number: i32,
    title: String,
    state: String,
    pull_request: Option<Value>,
    repository_url: String,
    created_at: Option<String>,
}

fn item_repo(item: &WorkItem) -> Result<&str, String> {
    let repo = item
        .repository_url
        .strip_prefix("https://api.github.com/repos/")
        .ok_or("工作项来源无效。")?;
    validate_repository(repo)?;
    if item.number < 1 || item.title.is_empty() || !matches!(item.state.as_str(), "open" | "closed")
    {
        return Err("工作项格式无效。".into());
    }
    Ok(repo)
}

#[derive(Deserialize)]
struct Issue {
    #[serde(flatten)]
    item: WorkItem,
    body: Option<String>,
    labels: Vec<Label>,
    assignees: Vec<Assignee>,
    comments: u64,
    updated_at: String,
}
#[derive(Deserialize)]
struct Label {
    name: String,
}
#[derive(Deserialize)]
struct Assignee {
    login: String,
}

impl GitHub {
    pub async fn search_work_items(&self, q: SearchQuery) -> Result<Value, String> {
        let expression = q.expression()?;
        self.ensure_public(&q.repository).await?;
        let query = form_urlencoded::Serializer::new(String::new())
            .append_pair("q", &expression)
            .finish();
        let response = self
            .read(&format!(
                "search/issues?{query}&per_page=20&page={}",
                q.page
            ))
            .await?;
        let more = has_more(&response);
        let version = super::response_version(&response);
        #[derive(Deserialize)]
        struct Search {
            total_count: u64,
            incomplete_results: bool,
            items: Vec<WorkItem>,
        }
        let data: Search = response
            .json()
            .await
            .map_err(|_| "GitHub 搜索结果格式无效。")?;
        let mut items = Vec::new();
        let mut numbers = BTreeSet::new();
        let (since, until) = date_range(&q.since, &q.until)?;
        for row in data.items {
            let pr = row.pull_request.is_some();
            let merged_at = row
                .pull_request
                .as_ref()
                .and_then(|p| p["merged_at"].as_str());
            let created = row
                .created_at
                .as_deref()
                .map(str::parse::<jiff::Timestamp>)
                .transpose()
                .map_err(|_| "工作项创建时间无效。")?;

            if !item_repo(&row)?.eq_ignore_ascii_case(&q.repository)
                || matches!(q.kind, Kind::Issue) && pr
                || matches!(q.kind, Kind::Pr) && !pr
                || !numbers.insert(row.number)
                || since.is_some_and(|min| created.is_none_or(|t| t < min))
                || until.is_some_and(|max| created.is_none_or(|t| t > max))
                || matches!(q.state, State::Merged) && merged_at.is_none()
                || matches!(q.state, State::Open) && row.state != "open"
                || matches!(q.state, State::Closed | State::Merged) && row.state != "closed"
                || items.len() >= 20
            {
                return Err("搜索返回了范围外的工作项。".into());
            }
            let (kind, segment) = if pr {
                ("pr", "pull")
            } else {
                ("issue", "issues")
            };
            items.push(json!({"kind":kind,"number":row.number,"title":row.title,"state":row.state,
                "created_at":row.created_at, "merged_at":merged_at,
                "source_url":format!("https://github.com/{}/{segment}/{}",q.repository,row.number)}));
        }
        let more = more || data.total_count > q.page as u64 * 20;
        let mut meta = metadata(q.page, more && q.page < 50);
        meta["data_version"] = json!(version);
        Ok(json!({"repository":q.repository,"filters":q,
            "source_url":format!("https://github.com/{}/issues",q.repository),
            "items":items,"total_count":data.total_count,
            "incomplete":more || q.page>1 || data.incomplete_results || data.total_count>items.len() as u64,
            "meta":meta}))
    }

    pub async fn issue(&self, q: IssueQuery) -> Result<Value, String> {
        let IssueQuery {
            repository,
            issue_number,
            page,
        } = q;
        if issue_number < 1 {
            return Err("Issue 编号必须为正整数。".into());
        }
        let suffix = page_suffix(page)?;
        let resource = format!("issues/{issue_number}");
        let issue: Issue = self
            .get_resource(&repository, &resource)
            .await?
            .json()
            .await
            .map_err(|_| "GitHub Issue 格式无效。")?;
        if issue.item.number != issue_number
            || issue.item.pull_request.is_some()
            || !item_repo(&issue.item)?.eq_ignore_ascii_case(&repository)
        {
            return Err("该对象不是指定仓库的 Issue，请核对类型和编号。".into());
        }
        let source = format!("https://github.com/{repository}/{resource}");
        let (body, mut incomplete) = limit_text(issue.body, 6000);
        let (comments, more_comments) = if issue.comments > (page as u64 - 1) * 50 {
            let response = self
                .get_resource(
                    &repository,
                    &format!("{resource}/comments?per_page=50{suffix}"),
                )
                .await?;
            let more = has_more(&response) || issue.comments > page as u64 * 50;
            let (comments, clipped) = discussion(response, Scope::Discussion, &source).await?;
            incomplete |= clipped || issue.comments > comments.len() as u64;
            (comments, more)
        } else {
            (Vec::new(), false)
        };
        let timeline = self
            .get_resource(
                &repository,
                &format!("{resource}/timeline?per_page=100{suffix}"),
            )
            .await?;
        let more = more_comments || has_more(&timeline);
        let mut meta = metadata(page, more);
        meta["data_version"] =
            json!({"issue":issue.updated_at,"timeline":super::response_version(&timeline)});
        let events: Vec<Value> = timeline
            .json()
            .await
            .map_err(|_| "Issue 时间线格式无效。")?;
        let mut seen = BTreeSet::new();
        let mut linked = Vec::new();
        let mut external = Vec::new();
        // 只接受时间线确认的 PR。忽略文本中的编号，不跟随跨仓库链接。
        for event in events {
            let item = &event["source"]["issue"];
            if event["event"] != "cross-referenced" || !item["pull_request"].is_object() {
                continue;
            }
            let pr: WorkItem =
                serde_json::from_value(item.clone()).map_err(|_| "关联 PR 格式无效。")?;
            let repo = item_repo(&pr)?;
            if !seen.insert((repo.to_ascii_lowercase(), pr.number)) {
                continue;
            }
            if !repo.eq_ignore_ascii_case(&repository) {
                if item["repository"]["private"] == false
                    && item["repository"]["visibility"] == "public"
                {
                    external.push(format!("https://github.com/{repo}/pull/{}", pr.number));
                }
                continue;
            }
            linked.push(
                json!({"number":pr.number,"title":pr.title,"relation":"cross-referenced",
                "source_url":format!("https://github.com/{repository}/pull/{}",pr.number)}),
            );
        }
        Ok(
            json!({"repository":repository,"issue_number":issue_number,"source_url":source,
            "meta":meta,"incomplete":incomplete || more || page>1,
            "issue":{"title":issue.item.title,"state":issue.item.state,"body":body,
                "updated_at":issue.updated_at,
                "labels":issue.labels.into_iter().map(|v|v.name).collect::<Vec<_>>(),
                "assignees":issue.assignees.into_iter().map(|v|v.login).collect::<Vec<_>>(),
                "comments":comments,"linked_prs":linked,"external_sources":external}}),
        )
    }
}
