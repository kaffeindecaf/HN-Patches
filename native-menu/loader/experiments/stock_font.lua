-- Optional lab-only style step. Call before attaching the probe's own label.
-- The title probe does not load this file by default.
local function field(object, name)
    local ok, value = pcall(function() return object[name] end)
    if ok then return value end
end

return function(label, stock_label, log)
    local owned_font = field(label, "Font")
    local stock_font = field(stock_label, "Font")
    if not owned_font or not stock_font then
        log("Stock font experiment skipped: reflected Font fields unavailable.")
        return false, false
    end

    local font_changed = false
    local source_font = field(stock_font, "FontObject")
    local ok, valid = pcall(function() return source_font:IsValid() end)
    if ok and valid then
        log("Applying stock FontObject reference to the owned label.")
        local assigned = pcall(function() owned_font.FontObject = source_font end)
        font_changed = assigned and field(owned_font, "FontObject") == source_font
        log(font_changed and "Owned FontObject reference verified." or "Owned FontObject reference unavailable.")
    end

    local typeface_changed = false
    local source_typeface = field(stock_font, "TypefaceFontName")
    local named, name = pcall(function() return source_typeface:ToString() end)
    if named and type(name) == "string" and name ~= "" and name ~= "None" and FName ~= nil then
        log("Applying stock typeface name to the owned label.")
        local assigned = pcall(function() owned_font.TypefaceFontName = FName(name) end)
        local checked, chosen = pcall(function() return owned_font.TypefaceFontName:ToString() end)
        typeface_changed = assigned and checked and chosen == name
        log(typeface_changed and "Owned typeface name verified." or "Owned typeface name unavailable.")
    end
    return font_changed, typeface_changed
end
