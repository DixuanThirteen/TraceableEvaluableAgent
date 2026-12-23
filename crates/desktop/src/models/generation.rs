use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum Thinking {
    Default,
    Off,
    Low,
    Medium,
    High,
    Max,
    XHigh,
    Ultra,
}

#[derive(Clone, Copy, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
enum ToolSupport {
    Supported,
    DefaultOnly,
    Unsupported,
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(super) struct Capabilities {
    levels: Vec<Thinking>,
    can_disable: bool,
    tools: ToolSupport,
    sampling: bool,
}

pub(super) fn is_deepseek(model: &str) -> bool {
    model.to_ascii_lowercase().contains("deepseek")
}

fn available_levels(model: &str) -> &'static [Thinking] {
    use Thinking::*;
    if is_deepseek(model) {
        &[Low, High, Max]
    } else {
        &[Low, Medium, High, XHigh, Ultra]
    }
}

impl Capabilities {
    pub(super) fn for_model(model: &str) -> Self {
        Self {
            levels: available_levels(model).to_vec(),
            can_disable: true,
            tools: ToolSupport::Supported,
            sampling: true,
        }
    }

    pub(super) fn validate(&self, model: &str) -> Result<(), String> {
        let available = available_levels(model);
        for (index, level) in self.levels.iter().enumerate() {
            if !available.contains(level) || self.levels[..index].contains(level) {
                return Err("思考档位重复或与模型不匹配，请检查模型能力。".into());
            }
        }
        Ok(())
    }

    pub(super) fn check_tools(&self, thinking: Thinking) -> Result<(), String> {
        match self.tools {
            ToolSupport::Unsupported => {
                Err("当前模型不支持工具调用，请切换模型后再查询 PR。".into())
            }
            ToolSupport::DefaultOnly if thinking != Thinking::Default => {
                Err("当前模型仅在跟随模型默认时支持工具调用，请切换后再查询 PR。".into())
            }
            _ => Ok(()),
        }
    }
}

#[derive(Clone, Copy, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(super) struct Generation {
    #[serde(skip_serializing_if = "Option::is_none")]
    timeout_seconds: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    max_tokens: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    temperature: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    top_p: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    context_length: Option<u32>,
}

impl Generation {
    pub(super) fn timeout_seconds(self) -> u64 {
        self.timeout_seconds.unwrap_or(45)
    }

    // 保存偏好和为单次请求切换思考方式都经过这里。采样和工具限制也适用于临时选择。
    pub(super) fn validate(
        self,
        model: &str,
        capabilities: &Capabilities,
        thinking: Thinking,
    ) -> Result<(), String> {
        match thinking {
            Thinking::Default => {}
            Thinking::Off if !capabilities.can_disable => {
                return Err("当前模型不支持关闭思考，请跟随模型默认。".into());
            }
            Thinking::Off => {}
            level if !capabilities.levels.contains(&level) => {
                return Err("当前模型不支持此思考强度，请跟随模型默认。".into());
            }
            _ => {}
        }
        if !(1..=300).contains(&self.timeout_seconds()) {
            return Err("请求超时须为 1 至 300 秒。".into());
        }
        if self.max_tokens.is_some_and(|v| !(1..=131_072).contains(&v)) {
            return Err("最大输出量须为 1 至 131072 个 token。".into());
        }
        if let Some(context) = self.context_length {
            if !(1024..=2_000_000).contains(&context) {
                return Err("上下文长度须为 1024 至 2000000 个 token。".into());
            }
            if self.max_tokens.is_some_and(|output| output >= context) {
                return Err("最大输出量必须小于上下文长度。".into());
            }
        }
        if self.temperature.is_some_and(|v| !(0.0..=2.0).contains(&v))
            || self.top_p.is_some_and(|v| !(0.0..=1.0).contains(&v))
        {
            return Err("Temperature 须在 0 至 2 之间，Top P 须在 0 至 1 之间。".into());
        }
        if self.temperature.is_some() || self.top_p.is_some() {
            if !capabilities.sampling {
                return Err("当前模型不支持采样参数，请清空 Temperature 和 Top P。".into());
            }
            if is_deepseek(model) {
                let off = thinking == Thinking::Off;
                if self.temperature.is_some() && !off {
                    return Err("DeepSeek 仅在关闭思考时可指定 Temperature。".into());
                }
                if let Some(top_p) = self.top_p {
                    if model.to_ascii_lowercase().contains("flash") {
                        if off || top_p < 0.95 {
                            return Err(
                                "DeepSeek Flash 仅在思考模式下支持 Top P，范围为 0.95 至 1。"
                                    .into(),
                            );
                        }
                    } else if !off {
                        return Err("此 DeepSeek 模型仅在关闭思考时可指定 Top P。".into());
                    }
                }
            }
        }
        Ok(())
    }
}
