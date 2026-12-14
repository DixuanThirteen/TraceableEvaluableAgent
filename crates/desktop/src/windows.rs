use std::{
    os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle},
    ptr::null,
};
use tokio::process::Child;
use windows_sys::Win32::{
    System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JobObjectExtendedLimitInformation,
        SetInformationJobObject,
    },
    UI::{Shell::ShellExecuteW, WindowsAndMessaging::SW_SHOWNORMAL},
};

// The job also contains the MCP server spawned by Python. Windows releases
// our non-inherited job handle even if the desktop process exits abruptly.
pub fn supervise(child: &Child) -> Result<OwnedHandle, String> {
    let error = "无法管理 Python 子进程。";
    let process = child.raw_handle().ok_or(error)?;
    let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    // SAFETY: the new job is unnamed and owned here. The child and the correctly
    // sized limits structure both remain live throughout the Win32 calls.
    unsafe {
        let raw = CreateJobObjectW(null(), null());
        if raw.is_null() {
            return Err(error.into());
        }
        let job = OwnedHandle::from_raw_handle(raw);
        if SetInformationJobObject(
            job.as_raw_handle(),
            JobObjectExtendedLimitInformation,
            (&raw const limits).cast(),
            size_of_val(&limits) as u32,
        ) == 0
            || AssignProcessToJobObject(job.as_raw_handle(), process) == 0
        {
            return Err(error.into());
        }
        Ok(job)
    }
}

pub fn open(url: &str) -> Result<(), String> {
    let file: Vec<_> = url.encode_utf16().chain([0]).collect();
    // SAFETY: The canonical URL is a NUL-terminated wide string. No command
    // interpreter, executable name, arguments or working directory are supplied.
    let result = unsafe {
        ShellExecuteW(
            std::ptr::null_mut(),
            windows_sys::w!("open"),
            file.as_ptr(),
            null(),
            null(),
            SW_SHOWNORMAL,
        )
    };
    if result as isize <= 32 {
        return Err("无法打开浏览器，请检查默认浏览器设置。".into());
    }
    Ok(())
}
