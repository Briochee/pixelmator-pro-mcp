use AppleScript version "2.4"
use framework "Foundation"
use scripting additions

using terms from application id "com.pixelmatorteam.pixelmator.x"
on run argv
	set appPath to item 1 of argv
	set documentPath to item 2 of argv
	set includeText to ((item 3 of argv) is "1")
	set appLocation to (POSIX file appPath) as alias
	set documentFile to POSIX file documentPath
	set tabChar to character id 9
	set lineChar to character id 10
	set outputLines to {}
	set targetDocument to missing value

	tell application appLocation
		try
			set targetDocument to open documentFile
			set docWidth to width of targetDocument
			set docHeight to height of targetDocument
			set docResolution to resolution of targetDocument
			set docName to name of targetDocument
			set end of outputLines to "DOC" & tabChar & (docWidth as text) & tabChar & (docHeight as text) & tabChar & (docResolution as text) & tabChar & my base64Text(docName)
			set layerLines to my inspectLayers(layers of targetDocument, "", {}, includeText, tabChar)
			set outputLines to outputLines & layerLines
			close targetDocument saving no
			set AppleScript's text item delimiters to lineChar
			set outputText to outputLines as text
			set AppleScript's text item delimiters to ""
			return outputText
		on error errorMessage number errorNumber
			if targetDocument is not missing value then
				try
					close targetDocument saving no
				end try
			end if
			error errorMessage number errorNumber
		end try
	end tell
end run

on inspectLayers(layerItems, indexPrefix, namePrefix, includeText, tabChar)
	set outputLines to {}
	set itemNumber to 0
	repeat with layerItem in layerItems
		set itemNumber to itemNumber + 1
		set layerRef to contents of layerItem
		set layerName to ""
		set layerKind to "unknown"
		set layerVisible to ""
		set layerX to ""
		set layerY to ""
		set layerWidth to ""
		set layerHeight to ""
		set layerText to ""
		try
			set layerName to name of layerRef as text
		end try
		try
			set layerKind to kind of layerRef as text
		on error
			try
				set layerKind to class of layerRef as text
			end try
		end try
		try
			set layerVisible to visible of layerRef as text
		end try
		try
			set layerPosition to position of layerRef
			set layerX to item 1 of layerPosition as text
			set layerY to item 2 of layerPosition as text
		end try
		try
			set layerWidth to width of layerRef as text
		end try
		try
			set layerHeight to height of layerRef as text
		end try
		if includeText then
			try
				set layerText to text content of layerRef as text
			end try
		end if
		if indexPrefix is "" then
			set indexPath to itemNumber as text
		else
			set indexPath to indexPrefix & "/" & (itemNumber as text)
		end if
		set namePath to namePrefix & {layerName}
		set encodedPath to my encodePath(namePath)
		set layerLine to "L" & tabChar & indexPath & tabChar & encodedPath & tabChar & my base64Text(layerName) & tabChar & my base64Text(layerKind) & tabChar & layerVisible & tabChar & layerX & tabChar & layerY & tabChar & layerWidth & tabChar & layerHeight & tabChar & my base64Text(layerText)
		set end of outputLines to layerLine
		try
			set childLayers to layers of layerRef
			if (count of childLayers) > 0 then
				set outputLines to outputLines & my inspectLayers(childLayers, indexPath, namePath, includeText, tabChar)
			end if
		end try
	end repeat
	return outputLines
end inspectLayers

on joinWithSlash(valuesList)
	set oldDelimiters to AppleScript's text item delimiters
	set AppleScript's text item delimiters to "/"
	set joinedText to valuesList as text
	set AppleScript's text item delimiters to oldDelimiters
	return joinedText
end joinWithSlash

on encodePath(valuesList)
	set encodedParts to {}
	repeat with pathComponent in valuesList
		set end of encodedParts to my base64Text(contents of pathComponent)
	end repeat
	set oldDelimiters to AppleScript's text item delimiters
	set AppleScript's text item delimiters to "."
	set encodedText to encodedParts as text
	set AppleScript's text item delimiters to oldDelimiters
	return encodedText
end encodePath

on base64Text(valueText)
	set stringValue to current application's NSString's stringWithString:(valueText as text)
	set dataValue to stringValue's dataUsingEncoding:(current application's NSUTF8StringEncoding)
	return (dataValue's base64EncodedStringWithOptions:0) as text
end base64Text
end using terms from
