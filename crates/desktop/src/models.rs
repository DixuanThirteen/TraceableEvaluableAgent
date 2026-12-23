//! 配置文件只存公开字段和随机凭据引用。会话密钥仅由当前桌面进程持有。
mod endpoint;
mod environment;
mod generation;
pub(crate) use environment::Environment;
pub(crate) use generation::Thinking;
#[cfg(test)]
mod tests;

use std::{
    collections::HashMap,
    fs::{self, File},
    io::{ErrorKind, Write},
    path::{Path, PathBuf},
    sync::Mutex,
};

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use tauri::State;
use uuid::Uuid;

use crate::credentials::{Vault, WindowsVault};
use endpoint::{normalize, valid_label, validate_key};
use generation::{Capabilities, Generation, is_deepseek};

const STORAGE_ERROR: &str = "无法访问模型配置，请检查应用数据目录及文件权限。";
const INVALID_FILE: &str = "模型配置文件无效，请检查数据目录中的 model-profiles.json。";
const NO_KEY: &str = "当前模型缺少密钥，请在设置中重新填写 API Key。";
const MISSING: &str = "请先在设置中添加并选用模型配置。";

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
enum ApiType {
    ChatCompletions,
}

#[derive(Clone, Copy, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum Storage {
    Session,
    Local,
}

#[derive(Clone, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
struct Fields {
    name: String,
    api_type: ApiType,
    base_url: String,
    model: String,
    thinking: Thinking,
    capabilities: Option<Capabilities>,
    #[serde(default)]
    generation: Generation,
    storage: Storage,
}

impl Fields {
    fn validate_generation(&mut self) -> Result<(), String> {
        // A1 配置没有 capabilities，加载时按模型补齐，等到用户保存时再落盘。
        let capabilities = self
            .capabilities
            .get_or_insert_with(|| Capabilities::for_model(&self.model));
        capabilities.validate(&self.model)?;
        self.generation
            .validate(&self.model, capabilities, self.thinking)
    }
}

#[derive(Deserialize)]
pub(crate) struct Draft {
    id: Option<Uuid>,
    #[serde(flatten)]
    fields: Fields,
    #[serde(rename = "apiKey")]
    api_key: Option<String>,
}

#[derive(Clone, Serialize, Deserialize)]
struct Profile {
    id: Uuid,
    #[serde(flatten)]
    fields: Fields,
    credential: Option<Uuid>,
}

impl Profile {
    // 同一凭据引用不能跨用途、配置、开发/安装目录或接口地址复用。
    fn target(&self) -> Option<String> {
        let scope = if tauri::is_dev() { "dev" } else { "installed" };
        let digest = Sha256::digest(self.fields.base_url.as_bytes());
        Some(format!(
            "TraceableEvaluableAgent/{scope}/model/{}/{}/{digest:x}",
            self.id, self.credential?
        ))
    }
}

#[derive(Clone, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct Catalog {
    profiles: Vec<Profile>,
    selected_id: Option<Uuid>,
}

impl Catalog {
    // 只比较当前选择和实际请求参数。启动环境在进程内固定，密钥替换会生成新凭据引用。
    fn revision(&self) -> String {
        let Some(p) = self
            .profiles
            .iter()
            .find(|p| Some(p.id) == self.selected_id)
        else {
            return "environment".into();
        };
        let f = &p.fields;
        let active = json!([
            p.id,
            p.credential,
            f.api_type,
            f.base_url,
            f.model,
            f.thinking,
            f.capabilities,
            f.generation,
            f.storage
        ]);
        format!("{:x}", Sha256::digest(active.to_string()))
    }

    fn read(path: &Path) -> Result<Self, String> {
        let data = match fs::read(path) {
            Ok(data) => data,
            Err(e) if e.kind() == ErrorKind::NotFound => return Ok(Self::default()),
            Err(_) => return Err(STORAGE_ERROR.into()),
        };
        let mut catalog: Self = serde_json::from_slice(&data).map_err(|_| INVALID_FILE)?;
        let mut ids = std::collections::HashSet::new();
        for profile in &mut catalog.profiles {
            let fields = &mut profile.fields;
            if !ids.insert(profile.id)
                || !valid_label(fields.name.trim(), 80)
                || !valid_label(fields.model.trim(), 256)
                || normalize(&fields.base_url)? != fields.base_url
            {
                return Err(INVALID_FILE.into());
            }
            // 旧版允许所有模型使用 medium。按 DeepSeek 的兼容映射读取，不主动改写文件。
            if fields.capabilities.is_none()
                && fields.thinking == Thinking::Medium
                && is_deepseek(&fields.model)
            {
                fields.thinking = Thinking::High;
            }
            fields.validate_generation()?;
        }
        if catalog.selected_id.is_some_and(|id| !ids.contains(&id)) {
            return Err(INVALID_FILE.into());
        }
        Ok(catalog)
    }

    fn write(&self, path: &Path) -> Result<(), String> {
        let bytes = serde_json::to_vec_pretty(self).map_err(|_| STORAGE_ERROR)?;
        let temporary = path.with_extension("tmp");
        let save = || -> std::io::Result<()> {
            let mut file = File::create(&temporary)?;
            file.write_all(&bytes)?;
            file.sync_all()?;
            drop(file);
            fs::rename(&temporary, path)
        };
        if save().is_err() {
            let _ = fs::remove_file(temporary);
            return Err(STORAGE_ERROR.into());
        }
        Ok(())
    }

    fn find(&self, id: Uuid) -> Result<&Profile, String> {
        self.profiles
            .iter()
            .find(|p| p.id == id)
            .ok_or_else(|| "该配置已不存在，请重新打开设置。".into())
    }
}

// 唯一可返回 WebView 的配置视图，不包含密钥或凭据引用。
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Settings {
    revision: String,
    profiles: Vec<ProfileView>,
    selected_id: Option<Uuid>,
    environment: Option<EnvironmentView>,
    source: &'static str,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct ProfileView {
    id: Uuid,
    #[serde(flatten)]
    fields: Fields,
    has_key: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    key_error: Option<String>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct EnvironmentView {
    base_url: String,
    model: String,
    origin: &'static str,
    capabilities: Capabilities,
    generation: Generation,
}

// 在提交任务时解析一次。只提供给模型请求的标准输入，不实现 Debug 或前端序列化。
#[derive(Clone)]
pub(crate) struct Snapshot {
    base_url: String,
    model: String,
    api_key: String,
    thinking: Thinking,
    capabilities: Capabilities,
    generation: Generation,
}

impl Snapshot {
    pub(crate) fn from_parts(base_url: &str, model: &str, api_key: &str) -> Result<Self, String> {
        let base_url = normalize(base_url)?;
        let model = model.trim();
        let api_key = api_key.trim();
        validate_key(api_key)?;
        if !endpoint::valid_model(model) {
            return Err("请填写有效的模型 ID。".into());
        }
        if exposes_key(&base_url, api_key) || exposes_key(model, api_key) {
            return Err("请勿将密钥填写在服务地址或模型 ID 中。".into());
        }
        Ok(Self {
            base_url,
            model: model.into(),
            api_key: api_key.into(),
            thinking: Thinking::Default,
            capabilities: Capabilities::for_model(model),
            generation: Generation::default(),
        })
    }

    // 未指定时沿用配置。显式选择 default 则由模型决定强度，仅影响本次任务。
    pub(crate) fn with_thinking(mut self, thinking: Option<Thinking>) -> Result<Self, String> {
        if let Some(value) = thinking {
            self.generation
                .validate(&self.model, &self.capabilities, value)?;
            self.thinking = value;
        }
        Ok(self)
    }

    pub(crate) fn check_tools(&self) -> Result<(), String> {
        self.capabilities.check_tools(self.thinking)
    }

    pub(crate) fn timeout_seconds(&self) -> u64 {
        self.generation.timeout_seconds()
    }

    pub(crate) fn into_agent_request(self) -> Value {
        json!({
            "api_type": ApiType::ChatCompletions,
            "base_url": self.base_url,
            "model": self.model,
            "api_key": self.api_key,
            "thinking": self.thinking,
            "capabilities": self.capabilities,
            "generation": self.generation,
        })
    }
}

fn exposes_key(text: &str, key: &str) -> bool {
    text == key || (key.len() >= 8 && text.contains(key))
}

struct Store {
    file: PathBuf,
    vault: Box<dyn Vault>,
    session: HashMap<String, String>,
    environment: Option<Environment>,
}

impl Store {
    fn read_key(&self, profile: &Profile) -> Result<Option<String>, String> {
        let Some(target) = profile.target() else {
            return Ok(None);
        };
        let key = match profile.fields.storage {
            Storage::Session => self.session.get(&target).cloned(),
            Storage::Local => self.vault.get(&target)?,
        };
        if let Some(value) = &key {
            validate_key(value)?;
        }
        Ok(key)
    }

    fn key(&self, profile: &Profile) -> Result<String, String> {
        self.read_key(profile)?.ok_or_else(|| NO_KEY.to_owned())
    }

    fn forget(&mut self, profile: &Profile) -> Result<(), String> {
        if let Some(target) = profile.target() {
            match profile.fields.storage {
                Storage::Session => {
                    self.session.remove(&target);
                }
                Storage::Local => self.vault.remove(&target)?,
            }
        }
        Ok(())
    }

    fn view(&self, catalog: Catalog) -> Settings {
        let revision = catalog.revision();
        let profiles: Vec<_> = catalog
            .profiles
            .into_iter()
            .map(|p| {
                let key = self.read_key(&p);
                ProfileView {
                    id: p.id,
                    has_key: matches!(key, Ok(Some(_))),
                    key_error: key.err(),
                    fields: p.fields,
                }
            })
            .collect();
        let environment = self.environment.as_ref().map(|s| EnvironmentView {
            base_url: s.config.base_url.clone(),
            model: s.config.model.clone(),
            origin: s.origin,
            capabilities: s.config.capabilities.clone(),
            generation: s.config.generation,
        });
        let source = match catalog.selected_id {
            Some(id) if profiles.iter().any(|p| p.id == id && p.has_key) => "profile",
            None if environment.is_some() => "environment",
            _ => "missing",
        };
        Settings {
            revision,
            profiles,
            selected_id: catalog.selected_id,
            environment,
            source,
        }
    }

    fn resolve(&self, catalog: &Catalog) -> Result<Snapshot, String> {
        // 只有没有显式选择时才读取整套环境配置。失效的会话密钥不能触发隐式切换。
        let Some(id) = catalog.selected_id else {
            return self
                .environment
                .as_ref()
                .map(|env| env.config.clone())
                .ok_or_else(|| MISSING.into());
        };
        let profile = catalog.find(id)?;
        let fields = &profile.fields;
        let mut snapshot =
            Snapshot::from_parts(&fields.base_url, &fields.model, &self.key(profile)?)?;
        snapshot.thinking = fields.thinking;
        if let Some(capabilities) = &fields.capabilities {
            snapshot.capabilities = capabilities.clone();
        }
        snapshot.generation = fields.generation;
        Ok(snapshot)
    }

    // 编辑和获取模型列表走同一条地址绑定检查。前端不能直接指定凭据引用。
    fn bind(&self, catalog: &Catalog, draft: &Draft) -> Result<(String, String), String> {
        let base_url = normalize(&draft.fields.base_url)?;
        let original = draft.id.map(|id| catalog.find(id)).transpose()?;
        let key = match &draft.api_key {
            Some(key) => key.trim().to_owned(),
            None => {
                let profile = original.ok_or(NO_KEY)?;
                if profile.fields.base_url != base_url {
                    return Err("服务地址已改变，请为新地址重新填写 API Key。".into());
                }
                self.key(profile)?
            }
        };
        validate_key(&key)?;
        Ok((base_url, key))
    }

    // 文件写入失败时旧凭据仍有效。若系统无法撤销旧凭据，恢复原选择并清理本次新增的凭据。
    fn commit(
        &mut self,
        previous: &Catalog,
        next: Catalog,
        old: Option<&Profile>,
        new: Option<&Profile>,
    ) -> Result<Settings, String> {
        let result = next.write(&self.file).and_then(|()| {
            if let Some(old) = old
                && let Err(error) = self.forget(old)
            {
                previous.write(&self.file)?;
                return Err(error);
            }
            Ok(())
        });
        if let Err(error) = result {
            if let Some(new) = new {
                self.forget(new)?;
            }
            return Err(error);
        }
        Ok(self.view(next))
    }

    fn save(&mut self, catalog: Catalog, draft: Draft) -> Result<Settings, String> {
        let (base_url, key) = self.bind(&catalog, &draft)?;
        let mut fields = draft.fields;
        fields.base_url = base_url;
        fields.name = fields.name.trim().to_owned();
        fields.model = fields.model.trim().to_owned();
        if !valid_label(&fields.name, 80) || exposes_key(&fields.name, &key) {
            return Err("请填写有效的显示名，名称中不能包含密钥。".into());
        }
        Snapshot::from_parts(&fields.base_url, &fields.model, &key)?;
        fields.validate_generation()?;
        let old = draft.id.map(|id| catalog.find(id)).transpose()?;
        let keep =
            draft.api_key.is_none() && old.is_some_and(|p| p.fields.storage == fields.storage);
        let mut profile = Profile {
            id: draft.id.unwrap_or_else(Uuid::new_v4),
            fields,
            credential: old.and_then(|p| p.credential),
        };
        if !keep {
            // 先写入新的独立凭据，配置文件替换成功后才撤销旧凭据。
            profile.credential = Some(Uuid::new_v4());
            let target = profile.target().ok_or(NO_KEY)?;
            match profile.fields.storage {
                Storage::Session => {
                    self.session.insert(target, key);
                }
                Storage::Local => self.vault.put(&target, &key)?,
            }
        }
        let mut next = catalog.clone();
        next.selected_id = Some(profile.id);
        if let Some(item) = next.profiles.iter_mut().find(|p| p.id == profile.id) {
            *item = profile.clone();
        } else {
            next.profiles.push(profile.clone());
        }
        self.commit(
            &catalog,
            next,
            old.filter(|_| !keep),
            (!keep).then_some(&profile),
        )
    }

    fn select(&self, mut catalog: Catalog, id: Option<Uuid>) -> Result<Settings, String> {
        catalog.selected_id = id;
        if id.is_some() {
            self.resolve(&catalog)?;
        }
        catalog.write(&self.file)?;
        Ok(self.view(catalog))
    }

    fn remove(&mut self, catalog: Catalog, id: Uuid, delete: bool) -> Result<Settings, String> {
        let old = catalog.find(id)?;
        let mut next = catalog.clone();
        if delete {
            next.profiles.retain(|p| p.id != id);
            if next.selected_id == Some(id) {
                next.selected_id = None;
            }
        } else if let Some(profile) = next.profiles.iter_mut().find(|p| p.id == id) {
            profile.credential = None;
        }
        self.commit(&catalog, next, Some(old), None)
    }
}

pub(crate) struct Models(Mutex<Store>);

impl Models {
    pub(crate) fn new(data: &Path, environment: Option<Environment>) -> Self {
        Self(Mutex::new(Store {
            file: data.join("model-profiles.json"),
            vault: Box::new(WindowsVault),
            session: HashMap::new(),
            environment,
        }))
    }

    // 多个桌面实例可共享同一目录。锁只在读取快照或修改配置时持有，不跨网络请求。
    fn access<T>(
        &self,
        action: impl FnOnce(&mut Store, Catalog) -> Result<T, String>,
    ) -> Result<T, String> {
        let mut store = self.0.lock().map_err(|_| STORAGE_ERROR)?;
        fs::create_dir_all(store.file.parent().ok_or(STORAGE_ERROR)?).map_err(|_| STORAGE_ERROR)?;
        let lock = File::options()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(store.file.with_extension("lock"))
            .map_err(|_| STORAGE_ERROR)?;
        lock.lock().map_err(|_| STORAGE_ERROR)?;
        let catalog = Catalog::read(&store.file)?;
        action(&mut store, catalog)
    }

    fn for_check(&self, draft: Option<Draft>) -> Result<Snapshot, String> {
        self.access(|store, catalog| {
            let Some(mut draft) = draft else {
                return store
                    .environment
                    .as_ref()
                    .map(|env| env.config.clone())
                    .ok_or_else(|| MISSING.into());
            };
            let (url, key) = store.bind(&catalog, &draft)?;
            let mut snapshot = Snapshot::from_parts(&url, &draft.fields.model, &key)?;
            draft.fields.validate_generation()?;
            snapshot.thinking = draft.fields.thinking;
            snapshot.generation = draft.fields.generation;
            if let Some(capabilities) = draft.fields.capabilities {
                snapshot.capabilities = capabilities;
            }
            Ok(snapshot)
        })
    }

    pub(crate) fn snapshot_for(&self, revision: &str) -> Result<Snapshot, String> {
        self.access(|store, catalog| {
            // 同一把跨进程锁保护版本核对和取快照，避免检查后再被其他窗口切换。
            if catalog.revision() != revision {
                return Err("MODEL_CHANGED".into());
            }
            store.resolve(&catalog)
        })
    }

    #[cfg(test)]
    fn snapshot(&self) -> Result<Snapshot, String> {
        self.access(|store, catalog| store.resolve(&catalog))
    }
}

#[tauri::command]
pub(crate) fn get_model_settings(models: State<'_, Models>) -> Result<Settings, String> {
    models.access(|store, catalog| Ok(store.view(catalog)))
}

#[tauri::command]
pub(crate) fn save_model_profile(
    models: State<'_, Models>,
    draft: Draft,
) -> Result<Settings, String> {
    models.access(|store, catalog| store.save(catalog, draft))
}

#[tauri::command]
pub(crate) fn select_model_profile(
    models: State<'_, Models>,
    id: Option<Uuid>,
) -> Result<Settings, String> {
    models.access(|store, catalog| store.select(catalog, id))
}

#[tauri::command]
pub(crate) fn clear_model_key(models: State<'_, Models>, id: Uuid) -> Result<Settings, String> {
    models.access(|store, catalog| store.remove(catalog, id, false))
}

#[tauri::command]
pub(crate) fn delete_model_profile(
    models: State<'_, Models>,
    id: Uuid,
) -> Result<Settings, String> {
    models.access(|store, catalog| store.remove(catalog, id, true))
}

#[tauri::command]
pub(crate) async fn list_model_ids(
    models: State<'_, Models>,
    draft: Draft,
) -> Result<Vec<String>, String> {
    let (base_url, key) = models.access(|store, catalog| store.bind(&catalog, &draft))?;
    endpoint::list_ids(&base_url, &key).await
}

#[tauri::command]
pub(crate) async fn check_model_connection(
    models: State<'_, Models>,
    agent: State<'_, crate::bridge::Agent>,
    draft: Option<Draft>,
) -> Result<Value, String> {
    agent.check_model(models.for_check(draft)?).await
}
