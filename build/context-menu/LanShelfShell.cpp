// LanShelfShell.cpp - Windows 11 File Explorer context menu command.
//
// Loaded by the COM surrogate (dllhost.exe) through the sparse MSIX package.
// Implements IExplorerCommand and launches:
//
//     LanShelf.exe --share "<folder>"
//
// for folder, folder-background and drive selections.

#include <windows.h>
#include <shobjidl_core.h>
#include <shlobj.h>
#include <shlwapi.h>
#include <shlguid.h>
#include <exdisp.h>
#include <ocidl.h>
#include <wrl/client.h>

#include <algorithm>
#include <new>
#include <string>

using Microsoft::WRL::ComPtr;

namespace {

HINSTANCE g_instance = nullptr;
volatile LONG g_objectCount = 0;

constexpr wchar_t kCommandTitle[] = L"Share with LanShelf";
constexpr wchar_t kCommandToolTip[] =
    L"Share this folder with your phone over Wi-Fi";
constexpr wchar_t kRegistryKey[] = L"Software\\NazaTekh\\LanShelf";
constexpr wchar_t kInstallDirValue[] = L"InstallDir";
constexpr wchar_t kExeName[] = L"LanShelf.exe";
constexpr wchar_t kIconRelativePath[] = L"Assets\\LanShelf.ico";

void AddObjectRef() {
    InterlockedIncrement(&g_objectCount);
}

void ReleaseObjectRef() {
    InterlockedDecrement(&g_objectCount);
}

std::wstring JoinPath(const std::wstring& directory,
                      const std::wstring& name) {
    if (directory.empty()) {
        return name;
    }
    std::wstring result = directory;
    if (result.back() != L'\\' && result.back() != L'/') {
        result.push_back(L'\\');
    }
    result += name;
    return result;
}

bool IsExistingDirectory(const std::wstring& path) {
    const DWORD attributes = GetFileAttributesW(path.c_str());
    return attributes != INVALID_FILE_ATTRIBUTES &&
           (attributes & FILE_ATTRIBUTE_DIRECTORY) != 0;
}

std::wstring ReadInstallDirectory() {
    wchar_t buffer[32768] = {};
    DWORD size = sizeof(buffer);
    HKEY key = nullptr;
    if (RegOpenKeyExW(HKEY_CURRENT_USER, kRegistryKey, 0, KEY_QUERY_VALUE,
                      &key) == ERROR_SUCCESS) {
        DWORD type = 0;
        const LSTATUS status =
            RegQueryValueExW(key, kInstallDirValue, nullptr, &type,
                             reinterpret_cast<LPBYTE>(buffer), &size);
        RegCloseKey(key);
        if (status == ERROR_SUCCESS &&
            (type == REG_SZ || type == REG_EXPAND_SZ)) {
            std::wstring value(buffer, size / sizeof(wchar_t));
            while (!value.empty() && value.back() == L'\0') {
                value.pop_back();
            }
            if (type == REG_EXPAND_SZ && !value.empty()) {
                wchar_t expanded[32768] = {};
                const DWORD expandedLength = ExpandEnvironmentStringsW(
                    value.c_str(), expanded, ARRAYSIZE(expanded));
                if (expandedLength > 0 &&
                    expandedLength <= ARRAYSIZE(expanded)) {
                    value.assign(expanded);
                }
            }
            if (!value.empty()) {
                return value;
            }
        }
    }

    wchar_t localAppData[MAX_PATH] = {};
    const DWORD length =
        GetEnvironmentVariableW(L"LOCALAPPDATA", localAppData,
                                ARRAYSIZE(localAppData));
    if (length > 0 && length < ARRAYSIZE(localAppData)) {
        return JoinPath(localAppData, L"Programs\\LanShelf");
    }
    return {};
}

std::wstring ModuleDirectory() {
    wchar_t modulePath[32768] = {};
    const DWORD length =
        GetModuleFileNameW(g_instance, modulePath, ARRAYSIZE(modulePath));
    if (length == 0 || length >= ARRAYSIZE(modulePath)) {
        return {};
    }
    std::wstring path(modulePath, length);
    const size_t slash = path.find_last_of(L"\\/");
    if (slash == std::wstring::npos) {
        return {};
    }
    path.resize(slash + 1);
    return path;
}

std::wstring CommandIconPath() {
    const std::wstring moduleDirectory = ModuleDirectory();
    if (!moduleDirectory.empty()) {
        const std::wstring path =
            JoinPath(moduleDirectory, kIconRelativePath);
        if (GetFileAttributesW(path.c_str()) != INVALID_FILE_ATTRIBUTES) {
            return path;
        }
    }

    const std::wstring installDirectory = ReadInstallDirectory();
    if (!installDirectory.empty()) {
        const std::wstring path =
            JoinPath(installDirectory, kIconRelativePath);
        if (GetFileAttributesW(path.c_str()) != INVALID_FILE_ATTRIBUTES) {
            return path;
        }
    }
    return {};
}

HRESULT ShellItemPath(IShellItem* item, std::wstring& path) {
    if (item == nullptr) {
        return E_INVALIDARG;
    }
    PWSTR raw = nullptr;
    const HRESULT result = item->GetDisplayName(SIGDN_FILESYSPATH, &raw);
    if (FAILED(result)) {
        return result;
    }
    path.assign(raw);
    CoTaskMemFree(raw);
    return S_OK;
}

HRESULT FolderFromView(IShellView* view, std::wstring& folder) {
    if (view == nullptr) {
        return E_INVALIDARG;
    }
    ComPtr<IFolderView> folderView;
    HRESULT result =
        view->QueryInterface(IID_PPV_ARGS(folderView.GetAddressOf()));
    if (FAILED(result)) {
        return result;
    }
    ComPtr<IShellFolder> shellFolder;
    result = folderView->GetFolder(IID_PPV_ARGS(shellFolder.GetAddressOf()));
    if (FAILED(result)) {
        return result;
    }
    ComPtr<IPersistFolder2> persist;
    result =
        shellFolder->QueryInterface(IID_PPV_ARGS(persist.GetAddressOf()));
    if (FAILED(result)) {
        return result;
    }
    PIDLIST_ABSOLUTE pidl = nullptr;
    result = persist->GetCurFolder(&pidl);
    if (FAILED(result) || pidl == nullptr) {
        return FAILED(result) ? result : E_FAIL;
    }
    wchar_t buffer[32768] = {};
    const BOOL converted = SHGetPathFromIDListW(pidl, buffer);
    CoTaskMemFree(pidl);
    if (!converted) {
        return E_FAIL;
    }
    folder.assign(buffer);
    return folder.empty() ? E_FAIL : S_OK;
}

HRESULT FolderFromBrowser(IShellBrowser* browser, std::wstring& folder) {
    if (browser == nullptr) {
        return E_INVALIDARG;
    }
    ComPtr<IShellView> view;
    const HRESULT result = browser->QueryActiveShellView(view.GetAddressOf());
    if (FAILED(result)) {
        return result;
    }
    return FolderFromView(view.Get(), folder);
}

HRESULT FolderFromSite(IUnknown* site, std::wstring& folder) {
    if (site == nullptr) {
        return E_FAIL;
    }

    ComPtr<IShellView> view;
    if (SUCCEEDED(
            site->QueryInterface(IID_PPV_ARGS(view.GetAddressOf())))) {
        if (SUCCEEDED(FolderFromView(view.Get(), folder))) {
            return S_OK;
        }
    }

    ComPtr<IShellBrowser> browser;
    if (SUCCEEDED(
            site->QueryInterface(IID_PPV_ARGS(browser.GetAddressOf())))) {
        if (SUCCEEDED(FolderFromBrowser(browser.Get(), folder))) {
            return S_OK;
        }
    }

    ComPtr<IServiceProvider> provider;
    if (SUCCEEDED(
            site->QueryInterface(IID_PPV_ARGS(provider.GetAddressOf())))) {
        if (SUCCEEDED(provider->QueryService(
                SID_STopLevelBrowser,
                IID_PPV_ARGS(browser.ReleaseAndGetAddressOf())))) {
            if (SUCCEEDED(FolderFromBrowser(browser.Get(), folder))) {
                return S_OK;
            }
        }
    }
    return E_FAIL;
}

HRESULT FolderFromUrl(IWebBrowser2* browser, std::wstring& folder) {
    if (browser == nullptr) {
        return E_INVALIDARG;
    }
    BSTR url = nullptr;
    HRESULT result = browser->get_LocationURL(&url);
    if (FAILED(result) || url == nullptr) {
        return FAILED(result) ? result : E_FAIL;
    }

    wchar_t path[32768] = {};
    DWORD length = ARRAYSIZE(path);
    result = PathCreateFromUrlW(url, path, &length, 0);
    SysFreeString(url);
    if (FAILED(result)) {
        return result;
    }
    folder.assign(path);
    return folder.empty() ? E_FAIL : S_OK;
}

HRESULT FolderFromBrowserObject(IWebBrowser2* browser,
                                std::wstring& folder) {
    if (browser == nullptr) {
        return E_INVALIDARG;
    }

    ComPtr<IServiceProvider> provider;
    if (SUCCEEDED(browser->QueryInterface(
            IID_PPV_ARGS(provider.GetAddressOf())))) {
        ComPtr<IShellBrowser> shellBrowser;
        if (SUCCEEDED(provider->QueryService(
                SID_STopLevelBrowser,
                IID_PPV_ARGS(shellBrowser.GetAddressOf())))) {
            if (SUCCEEDED(FolderFromBrowser(shellBrowser.Get(), folder)) &&
                !folder.empty()) {
                return S_OK;
            }
        }
    }
    return FolderFromUrl(browser, folder);
}

int ZOrderRank(HWND target) {
    int rank = 0;
    for (HWND window = GetTopWindow(nullptr); window != nullptr;
         window = GetWindow(window, GW_HWNDNEXT)) {
        if (window == target) {
            return rank;
        }
        if (++rank >= 1000) {
            break;
        }
    }
    return 1000;
}

int ExplorerWindowScore(HWND window, HWND foreground, HWND rootOwner) {
    if (window == nullptr || !IsWindow(window) || !IsWindowVisible(window)) {
        return -1;
    }

    wchar_t className[64] = {};
    if (GetClassNameW(window, className, ARRAYSIZE(className)) == 0) {
        return -1;
    }
    const bool cabinet = _wcsicmp(className, L"CabinetWClass") == 0;
    const bool explore = _wcsicmp(className, L"ExploreWClass") == 0;
    if (!cabinet && !explore) {
        return -1;
    }

    int score = cabinet ? 30 : 20;
    if (window == foreground) {
        score += 1000;
    }
    if (window == rootOwner) {
        score += 900;
    }
    if (foreground != nullptr &&
        GetAncestor(foreground, GA_ROOT) == window) {
        score += 800;
    }
    if (foreground != nullptr && IsChild(window, foreground)) {
        score += 700;
    }
    if (IsIconic(window)) {
        score -= 200;
    }
    score += 1000 - std::min(ZOrderRank(window), 999);
    return score;
}

HRESULT FolderFromActiveExplorer(std::wstring& folder) {
    ComPtr<IShellWindows> windows;
    HRESULT result = CoCreateInstance(
        CLSID_ShellWindows, nullptr, CLSCTX_ALL,
        IID_PPV_ARGS(windows.GetAddressOf()));
    if (FAILED(result)) {
        return result;
    }

    long count = 0;
    result = windows->get_Count(&count);
    if (FAILED(result) || count <= 0) {
        return E_FAIL;
    }

    const HWND foreground = GetForegroundWindow();
    const HWND rootOwner =
        foreground != nullptr ? GetAncestor(foreground, GA_ROOTOWNER) : nullptr;

    ComPtr<IWebBrowser2> best;
    int bestScore = -1;
    ComPtr<IWebBrowser2> fallback;

    for (long index = 0; index < count; ++index) {
        VARIANT itemIndex;
        VariantInit(&itemIndex);
        itemIndex.vt = VT_I4;
        itemIndex.lVal = index;

        ComPtr<IDispatch> dispatch;
        if (FAILED(windows->Item(itemIndex, dispatch.GetAddressOf())) ||
            !dispatch) {
            continue;
        }

        ComPtr<IWebBrowser2> browser;
        if (FAILED(dispatch->QueryInterface(
                IID_PPV_ARGS(browser.GetAddressOf()))) ||
            !browser) {
            continue;
        }

        SHANDLE_PTR rawWindow = 0;
        if (FAILED(browser->get_HWND(&rawWindow)) || rawWindow == 0) {
            continue;
        }
        const HWND window = reinterpret_cast<HWND>(rawWindow);
        const int score =
            ExplorerWindowScore(window, foreground, rootOwner);
        if (score < 0) {
            continue;
        }
        if (!fallback) {
            fallback = browser;
        }
        if (score > bestScore) {
            bestScore = score;
            best = browser;
        }
    }

    if (best) {
        result = FolderFromBrowserObject(best.Get(), folder);
        if (SUCCEEDED(result) && !folder.empty()) {
            return S_OK;
        }
    }
    if (fallback) {
        result = FolderFromBrowserObject(fallback.Get(), folder);
        if (SUCCEEDED(result) && !folder.empty()) {
            return S_OK;
        }
    }
    return E_FAIL;
}

std::wstring QuoteForCommandLine(const std::wstring& value) {
    std::wstring quoted = L"\"";
    size_t backslashes = 0;
    for (const wchar_t character : value) {
        if (character == L'\\') {
            ++backslashes;
            quoted.push_back(character);
        } else if (character == L'"') {
            quoted.append(backslashes + 1, L'\\');
            quoted.push_back(character);
            backslashes = 0;
        } else {
            backslashes = 0;
            quoted.push_back(character);
        }
    }
    quoted.append(backslashes, L'\\');
    quoted.push_back(L'"');
    return quoted;
}

HRESULT LaunchLanShelf(const std::wstring& folder) {
    const std::wstring installDirectory = ReadInstallDirectory();
    if (installDirectory.empty()) {
        return HRESULT_FROM_WIN32(ERROR_FILE_NOT_FOUND);
    }
    const std::wstring executable =
        JoinPath(installDirectory, kExeName);
    if (GetFileAttributesW(executable.c_str()) == INVALID_FILE_ATTRIBUTES) {
        return HRESULT_FROM_WIN32(ERROR_FILE_NOT_FOUND);
    }

    std::wstring target = folder;
    if (!target.empty() && target.back() == L'\\') {
        // A trailing backslash before the closing quote would escape the
        // quote in the command line. "C:\." normalizes to "C:\".
        target.push_back(L'.');
    }

    std::wstring commandLine = QuoteForCommandLine(executable);
    commandLine += L" --share ";
    commandLine += QuoteForCommandLine(target);

    STARTUPINFOW startupInfo = {};
    startupInfo.cb = sizeof(startupInfo);
    PROCESS_INFORMATION processInfo = {};
    if (!CreateProcessW(executable.c_str(), commandLine.data(), nullptr,
                        nullptr, FALSE, 0, nullptr,
                        installDirectory.c_str(), &startupInfo,
                        &processInfo)) {
        return HRESULT_FROM_WIN32(GetLastError());
    }
    CloseHandle(processInfo.hThread);
    CloseHandle(processInfo.hProcess);
    return S_OK;
}

void ShowMessage(const wchar_t* message, UINT icon) {
    MessageBoxW(GetForegroundWindow(), message, L"LanShelf",
                MB_OK | icon | MB_SETFOREGROUND);
}

}  // namespace

class __declspec(uuid("5E4BFFE8-1756-4C75-B8CF-E48D76FE081C"))
    ShareCommand final : public IExplorerCommand, public IObjectWithSite {
  public:
    ShareCommand() { AddObjectRef(); }

    // IUnknown
    IFACEMETHODIMP QueryInterface(REFIID riid, void** object) override {
        if (object == nullptr) {
            return E_POINTER;
        }
        *object = nullptr;
        if (riid == IID_IUnknown || riid == IID_IExplorerCommand) {
            *object = static_cast<IExplorerCommand*>(this);
        } else if (riid == IID_IObjectWithSite) {
            *object = static_cast<IObjectWithSite*>(this);
        } else {
            return E_NOINTERFACE;
        }
        AddRef();
        return S_OK;
    }

    IFACEMETHODIMP_(ULONG) AddRef() override {
        return InterlockedIncrement(&referenceCount_);
    }

    IFACEMETHODIMP_(ULONG) Release() override {
        const ULONG count = InterlockedDecrement(&referenceCount_);
        if (count == 0) {
            delete this;
        }
        return count;
    }

    // IExplorerCommand
    IFACEMETHODIMP GetTitle(IShellItemArray*, PWSTR* title) override {
        if (title == nullptr) {
            return E_POINTER;
        }
        return SHStrDupW(kCommandTitle, title);
    }

    IFACEMETHODIMP GetIcon(IShellItemArray*, PWSTR* icon) override {
        if (icon == nullptr) {
            return E_POINTER;
        }
        const std::wstring path = CommandIconPath();
        if (path.empty()) {
            *icon = nullptr;
            return E_NOTIMPL;
        }
        return SHStrDupW(path.c_str(), icon);
    }

    IFACEMETHODIMP GetToolTip(IShellItemArray*, PWSTR* toolTip) override {
        if (toolTip == nullptr) {
            return E_POINTER;
        }
        return SHStrDupW(kCommandToolTip, toolTip);
    }

    IFACEMETHODIMP GetCanonicalName(GUID* commandName) override {
        if (commandName == nullptr) {
            return E_POINTER;
        }
        *commandName = __uuidof(ShareCommand);
        return S_OK;
    }

    IFACEMETHODIMP GetState(IShellItemArray* items, BOOL,
                            EXPCMDSTATE* state) override {
        if (state == nullptr) {
            return E_POINTER;
        }
        *state = ECS_ENABLED;

        if (items == nullptr) {
            return S_OK;
        }
        DWORD count = 0;
        if (FAILED(items->GetCount(&count))) {
            *state = ECS_DISABLED;
            return S_OK;
        }
        if (count == 0) {
            return S_OK;
        }
        if (count != 1) {
            *state = ECS_DISABLED;
            return S_OK;
        }

        ComPtr<IShellItem> item;
        if (FAILED(items->GetItemAt(0, item.GetAddressOf())) || !item) {
            *state = ECS_DISABLED;
            return S_OK;
        }
        std::wstring path;
        if (FAILED(ShellItemPath(item.Get(), path)) ||
            !IsExistingDirectory(path)) {
            *state = ECS_DISABLED;
        }
        return S_OK;
    }

    IFACEMETHODIMP Invoke(IShellItemArray* items, IBindCtx*) override {
        std::wstring folder;
        HRESULT result = S_OK;
        bool background = (items == nullptr);

        if (items != nullptr) {
            DWORD count = 0;
            if (FAILED(items->GetCount(&count))) {
                return E_FAIL;
            }
            if (count > 1) {
                return E_INVALIDARG;
            }
            if (count == 1) {
                background = false;
                ComPtr<IShellItem> item;
                if (FAILED(items->GetItemAt(0, item.GetAddressOf())) ||
                    !item) {
                    return E_FAIL;
                }
                result = ShellItemPath(item.Get(), folder);
                if (FAILED(result)) {
                    return result;
                }
            } else {
                background = true;
            }
        }

        // Folder-background commands have no selection. Use the site's
        // active view first, then the foreground Explorer window.
        if (background || folder.empty()) {
            result = FolderFromSite(site_.Get(), folder);
            if (FAILED(result) || folder.empty()) {
                result = FolderFromActiveExplorer(folder);
            }
        }

        if (FAILED(result) || folder.empty() ||
            !IsExistingDirectory(folder)) {
            ShowMessage(
                L"LanShelf could not determine the current folder.\n"
                L"Open the folder in File Explorer and try again.",
                MB_ICONINFORMATION);
            return FAILED(result) ? result : E_FAIL;
        }

        result = LaunchLanShelf(folder);
        if (FAILED(result)) {
            ShowMessage(
                L"LanShelf could not be started. Reinstall LanShelf "
                L"and try again.",
                MB_ICONERROR);
        }
        return result;
    }

    IFACEMETHODIMP GetFlags(EXPCMDFLAGS* flags) override {
        if (flags == nullptr) {
            return E_POINTER;
        }
        *flags = ECF_DEFAULT;
        return S_OK;
    }

    IFACEMETHODIMP EnumSubCommands(IEnumExplorerCommand** commands) override {
        if (commands == nullptr) {
            return E_POINTER;
        }
        *commands = nullptr;
        return E_NOTIMPL;
    }

    // IObjectWithSite
    IFACEMETHODIMP SetSite(IUnknown* site) override {
        site_ = site;
        return S_OK;
    }

    IFACEMETHODIMP GetSite(REFIID riid, void** site) override {
        if (site == nullptr) {
            return E_POINTER;
        }
        *site = nullptr;
        return site_ ? site_->QueryInterface(riid, site) : E_FAIL;
    }

  private:
    ~ShareCommand() { ReleaseObjectRef(); }

    volatile LONG referenceCount_ = 1;
    ComPtr<IUnknown> site_;
};

class ClassFactory final : public IClassFactory {
  public:
    ClassFactory() { AddObjectRef(); }

    IFACEMETHODIMP QueryInterface(REFIID riid, void** object) override {
        if (object == nullptr) {
            return E_POINTER;
        }
        *object = nullptr;
        if (riid == IID_IUnknown || riid == IID_IClassFactory) {
            *object = static_cast<IClassFactory*>(this);
            AddRef();
            return S_OK;
        }
        return E_NOINTERFACE;
    }

    IFACEMETHODIMP_(ULONG) AddRef() override {
        return InterlockedIncrement(&referenceCount_);
    }

    IFACEMETHODIMP_(ULONG) Release() override {
        const ULONG count = InterlockedDecrement(&referenceCount_);
        if (count == 0) {
            delete this;
        }
        return count;
    }

    IFACEMETHODIMP CreateInstance(IUnknown* outer, REFIID riid,
                                  void** object) override {
        if (outer != nullptr) {
            return CLASS_E_NOAGGREGATION;
        }
        ShareCommand* command = new (std::nothrow) ShareCommand();
        if (command == nullptr) {
            return E_OUTOFMEMORY;
        }
        const HRESULT result = command->QueryInterface(riid, object);
        command->Release();
        return result;
    }

    IFACEMETHODIMP LockServer(BOOL lock) override {
        if (lock) {
            AddObjectRef();
        } else {
            ReleaseObjectRef();
        }
        return S_OK;
    }

  private:
    ~ClassFactory() { ReleaseObjectRef(); }

    volatile LONG referenceCount_ = 1;
};

BOOL APIENTRY DllMain(HMODULE module, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        g_instance = module;
        DisableThreadLibraryCalls(module);
    }
    return TRUE;
}

STDAPI DllCanUnloadNow() {
    return g_objectCount == 0 ? S_OK : S_FALSE;
}

STDAPI DllGetClassObject(REFCLSID clsid, REFIID riid, void** object) {
    if (object == nullptr) {
        return E_POINTER;
    }
    *object = nullptr;
    if (!IsEqualCLSID(clsid, __uuidof(ShareCommand))) {
        return CLASS_E_CLASSNOTAVAILABLE;
    }
    ClassFactory* factory = new (std::nothrow) ClassFactory();
    if (factory == nullptr) {
        return E_OUTOFMEMORY;
    }
    const HRESULT result = factory->QueryInterface(riid, object);
    factory->Release();
    return result;
}
